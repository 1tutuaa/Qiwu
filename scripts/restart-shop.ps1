param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$runtimeRoot = Join-Path $env:LOCALAPPDATA 'CampusDash'
$stateFile = Join-Path $runtimeRoot 'processes.json'
$lock = New-Object System.Threading.Mutex($false, 'Local\QiwuShopRestart')
$ownsLock = $false

# 早期启动脚本可能只登记了部分服务。仅接回路径、进程关系和启动参数均吻合的监听者。
function Find-Owner($name, $listenerId) {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$listenerId"
    if (!$p) { return }
    switch ($name) {
        'shop-agent' {
            $expected = Join-Path $projectRoot 'agent\.venv\Scripts\python.exe'
            if ($p.ExecutablePath -ne $expected) {
                if ($p.Name -ne 'python.exe') { return }
                $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)"
            }
            if ($p.ExecutablePath -ne $expected -or
                ($p.CommandLine -replace '"','') -notmatch '\s-m\s+uvicorn\s+app\.commerce\.server:app\s+--host\s+127\.0\.0\.1\s+--port\s+8011\s*$') { return }
        }
        'frontend' {
            $root = Join-Path $runtimeRoot 'nginx'
            $master = [int](Get-Content -LiteralPath (Join-Path $root 'logs\nginx.pid') -Raw)
            if ($p.ExecutablePath -ne "$root\nginx.exe" -or $master -notin @($p.ProcessId, $p.ParentProcessId)) { return }
            $p = Get-CimInstance Win32_Process -Filter "ProcessId=$master"
            $prefix = $root.Replace('\','/') + '/'
            if ($p.ExecutablePath -ne "$root\nginx.exe" -or
                ($p.CommandLine -replace '"','') -notmatch ('\s-p\s+' + [regex]::Escape($prefix) + '\s+-c\s+conf/nginx\.conf\s*$')) { return }
        }
        default { return }
    }
    return Get-Process -Id $p.ProcessId -ErrorAction Stop
}

try {
    try { $ownsLock = $lock.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $ownsLock = $true }
    if (!$ownsLock) { Write-Host '商城正在启动或重启，请等待上一个窗口完成。'; return }
    $entries = @()
    if (Test-Path -LiteralPath $stateFile) {
        $entries = @(Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json | ForEach-Object { $_ } | Where-Object { $_ })
    }
    $alive = @()
    foreach ($entry in $entries) {
        $p = Get-Process -Id $entry.Id -ErrorAction SilentlyContinue
        if (!$p -or $p.StartTime.ToUniversalTime().Ticks -ne [long]$entry.StartTimeTicks) { continue }
        if ($entry.ProjectRoot -ne $projectRoot -or $p.Path -ne $entry.Executable) {
            throw "服务 $($entry.Name) 的归属与当前商城不符，请先检查。"
        }
        $alive += $entry
    }
    # Worker 没有监听端口；旧启动记录漏掉它时，Windows 仍会锁住 Maven 要替换的 JAR。
    # 同时找出所有运行本项目 Worker JAR 的实例，交给正常的停止流程逐个等待退出。
    $workerJar = Join-Path $projectRoot 'backend\shop-worker\target\shop-worker-1.0.0-SNAPSHOT.jar'
    $javaExe = Join-Path $runtimeRoot 'tools\jdk-21.0.12.1+1\bin\java.exe'
    $jarArgument = '(?:^|\s)"?-jar"?\s+(?:"' + [regex]::Escape($workerJar) + '"|' + [regex]::Escape($workerJar) + ')(?=\s|$)'
    foreach ($worker in Get-CimInstance Win32_Process -Filter "Name='java.exe'") {
        if ($worker.ExecutablePath -ne $javaExe -or $worker.CommandLine -notmatch $jarArgument) { continue }
        if ($alive | Where-Object Id -eq $worker.ProcessId) { continue }
        $process = Get-Process -Id $worker.ProcessId -ErrorAction SilentlyContinue
        if (!$process -or $process.Path -ne $javaExe) { continue }
        $alive += [pscustomobject]@{Name='worker'; Id=$process.Id; Executable=$process.Path;
            StartTimeTicks=$process.StartTime.ToUniversalTime().Ticks; ProjectRoot=$projectRoot}
        Write-Host "已识别 worker (PID $($process.Id))"
    }
    $ports = [ordered]@{mysql=3307; redis=6380; 'mq-nameserver'=9876; 'mq-broker'=8081; backend=8080; 'shop-agent'=8011; frontend=5174}
    $listeners = Get-NetTCPConnection -State Listen
    foreach ($name in $ports.Keys) {
        $port = $ports[$name]
        foreach ($listenerId in @($listeners | Where-Object LocalPort -eq $port | Select-Object -ExpandProperty OwningProcess -Unique)) {
            $entry = $alive | Where-Object Name -eq $name
            if ($entry -and $entry.Id -eq $listenerId) { continue }
            if ($name -eq 'mysql' -and $entry) {
                # Windows MySQL 由已登记的父进程启动同路径子进程监听端口。
                $child = Get-CimInstance Win32_Process -Filter "ProcessId=$listenerId"
                if ($child.ParentProcessId -eq $entry.Id -and $child.ExecutablePath -eq $entry.Executable) { continue }
            }
            $owner = Find-Owner $name $listenerId
            if (!$owner -or ($entry -and $entry.Id -ne $owner.Id)) {
                throw "端口 $port 已被未识别的进程占用（PID $listenerId），请检查后重试。"
            }
            if (!$entry) {
                $alive += [pscustomobject]@{ Name=$name; Id=$owner.Id; Executable=$owner.Path;
                    StartTimeTicks=$owner.StartTime.ToUniversalTime().Ticks; ProjectRoot=$projectRoot }
                Write-Host "已识别 $name (PID $($owner.Id))"
            }
        }
    }
    if ($CheckOnly) { Write-Host "检查通过，识别到 $($alive.Count) 个已启动的服务。"; return }

    # 单独调用停止和启动脚本，沿用数据库关闭、Java 打包和前端发布流程。
    $shell = Join-Path $PSHOME 'powershell.exe'
    if (!(Test-Path $shell)) { $shell = 'powershell.exe' }
    if ($alive.Count) {
        ConvertTo-Json -InputObject @($alive) -Depth 4 | Set-Content -LiteralPath $stateFile -Encoding UTF8
        Write-Host '正在停止商城服务……'
        & $shell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'stop-local.ps1')
        if ($LASTEXITCODE) { throw '停止服务失败。请检查上面的错误。' }
    }
    Write-Host '正在构建并启动商城……'
    & $shell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'start-local.ps1') -Rebuild
    if ($LASTEXITCODE) { throw '启动失败。请检查上面的错误。' }
    $health = Invoke-RestMethod 'http://127.0.0.1:5174/shop-agent/health' -TimeoutSec 15
    if ($health.status -ne 'ok') { throw '商城页面已启动，但导购健康检查失败。' }
    if (!$health.product_search.reranker_configured) {
        throw '商品精排未配置，请检查 agent/.env 中的 RERANKER 设置。'
    }
    # 首次启动要把商品编码写入 Qdrant。网页可以先用，索引完成后再报告混合检索就绪。
    if ($health.product_search.vector_notice -eq 'index_building') {
        Write-Host "正在准备 $($health.product_search.skus) 个商品规格的向量索引，首次启动可能需要几分钟……"
        $deadline = (Get-Date).AddSeconds([Math]::Max(90, [int]$health.product_search.skus + 30))
        do {
            Start-Sleep -Seconds 3
            $health = Invoke-RestMethod 'http://127.0.0.1:5174/shop-agent/health' -TimeoutSec 10
        } while ($health.product_search.vector_notice -eq 'index_building' -and (Get-Date) -lt $deadline)
    }
    if ($health.product_search.vector_mode -ne 'hybrid') {
        throw "商品向量索引未就绪：$($health.product_search.vector_notice)。请检查 Qdrant 和 Agent 日志。"
    }
    Write-Host '商品混合检索已就绪，精排已配置。'
    Write-Host '商城与导购均已就绪：http://127.0.0.1:5174/'
} finally {
    if ($ownsLock) { $lock.ReleaseMutex() }
    $lock.Dispose()
}
