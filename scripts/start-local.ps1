param([switch]$Rebuild, [switch]$UseIdea)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$runtimeRoot = Join-Path $env:LOCALAPPDATA 'CampusDash'
$logRoot = Join-Path $runtimeRoot 'logs'
$stateFile = Join-Path $runtimeRoot 'processes.json'
$javaHome = Join-Path $runtimeRoot 'tools\jdk-21.0.12.1+1'
$javaExe = Join-Path $javaHome 'bin\java.exe'
$mqHome = Join-Path $runtimeRoot 'tools\rocketmq-all-5.3.1-bin-release'
$redisHome = Join-Path $runtimeRoot 'tools\redis-7.4.11\Redis-7.4.11-Windows-x64-msys2'
$backendRoot = Join-Path $projectRoot 'backend'
$frontendRoot = Join-Path $projectRoot 'frontend'
$managed = New-Object 'System.Collections.Generic.List[object]'
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
if (Test-Path -LiteralPath $stateFile) {
    $savedProcesses = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($entry in $savedProcesses) {
        if ($entry) { $managed.Add($entry) }
    }
}

function Save-State {
    ConvertTo-Json -InputObject @($managed.ToArray()) -Depth 4 |
        Set-Content -LiteralPath $stateFile -Encoding UTF8
}

function Test-ManagedProcess($Entry) {
    $process = Get-Process -Id $Entry.Id -ErrorAction SilentlyContinue
    return $process -and $process.StartTime.ToUniversalTime().Ticks -eq [long]$Entry.StartTimeTicks
}

function Wait-Port([int]$Port, [int]$Seconds = 60, [int]$ProcessId = 0) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    do {
        if ($ProcessId -and -not (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) {
            throw "Process $ProcessId exited before port $Port was ready. Check $logRoot"
        }
        $client = New-Object Net.Sockets.TcpClient
        try {
            $pending = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
            if ($pending.AsyncWaitHandle.WaitOne(300)) {
                $client.EndConnect($pending)
                return
            }
        } catch {} finally { $client.Dispose() }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    throw "Port $Port did not become ready. Check $logRoot"
}

function Start-Managed([string]$Name, [string]$Executable, [string[]]$Arguments,
                       [string]$Directory, [int]$Port = 0) {
    $old = @($managed | Where-Object { $_.Name -eq $Name })
    foreach ($entry in $old) {
        if (Test-ManagedProcess $entry) {
            Write-Host "$Name is already running (PID $($entry.Id))."
            return
        }
        [void]$managed.Remove($entry)
    }
    if ($Port -and (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)) {
        throw "Port $Port is occupied by another process. Stop it explicitly before starting $Name."
    }
    if (-not (Test-Path -LiteralPath $Executable)) { throw "Missing executable: $Executable" }
    # Every argument is quoted separately; no command shell is used for service processes.
    $argumentLine = ($Arguments | ForEach-Object { '"' + $_.Replace('"', '\"') + '"' }) -join ' '
    $process = Start-Process -FilePath $Executable -ArgumentList $argumentLine `
        -WorkingDirectory $Directory -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logRoot "$Name.out.log") `
        -RedirectStandardError (Join-Path $logRoot "$Name.err.log")
    $managed.Add([pscustomobject]@{
        Name = $Name; Id = $process.Id; Executable = $Executable
        StartTimeTicks = $process.StartTime.ToUniversalTime().Ticks
        ProjectRoot = $projectRoot
    })
    Save-State
    Write-Host "Started $Name (PID $($process.Id))."
    if ($Port) { Wait-Port $Port -Seconds 120 -ProcessId $process.Id }
}

if (-not (Test-Path -LiteralPath $javaExe)) { throw "Local runtime is missing: $javaExe" }
if (-not (Test-Path -LiteralPath (Join-Path $runtimeRoot 'config\mysql-password.xml'))) {
    throw 'Database credentials have not been initialized on this Windows account.'
}
$env:JAVA_HOME = $javaHome
$env:Path = "$javaHome\bin;$env:Path"
$env:SPRING_DATASOURCE_URL = 'jdbc:mysql://127.0.0.1:3307/campus_dash?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=Asia/Shanghai&rewriteBatchedStatements=true'
$env:SPRING_DATASOURCE_USERNAME = 'campus_dash'
$env:SPRING_DATASOURCE_PASSWORD = [Net.NetworkCredential]::new('',
    (Import-Clixml -LiteralPath (Join-Path $runtimeRoot 'config\mysql-password.xml'))).Password
$env:SPRING_DATA_REDIS_HOST = '127.0.0.1'
$env:SPRING_DATA_REDIS_PORT = '6380'
$env:SPRING_DATA_REDIS_PASSWORD = ''
# 移除 URL 覆盖，让 Redis 使用上面的 host/port；PowerShell 7 会保留空字符串环境变量。
Remove-Item Env:\SPRING_DATA_REDIS_URL -ErrorAction SilentlyContinue
$env:ROCKETMQ_HOME = $mqHome
$env:NAMESRV_ADDR = '127.0.0.1:9876'

if ($Rebuild) {
    foreach ($entry in $managed) {
        if (Test-ManagedProcess $entry) { throw 'Run stop-local.cmd before rebuilding.' }
    }
    Push-Location $backendRoot
    try {
        & 'D:\maven\apache-maven-3.9.11\bin\mvn.cmd' -B -ntp '-Dmaven.test.skip=true' -pl shop-server,shop-worker -am package
        if ($LASTEXITCODE) { throw 'Backend build failed.' }
    } finally { Pop-Location }
}

Start-Managed 'mysql' 'D:\mysql\bin\mysqld.exe' @("--defaults-file=$runtimeRoot\config\mysql.ini") $runtimeRoot 3307
Start-Managed 'redis' (Join-Path $redisHome 'redis-server.exe') @('../../config/redis.conf') (Join-Path $runtimeRoot 'data\redis') 6380
$mqClassPath = "$mqHome\conf;$mqHome\lib\*"
$mqCommon = @('-Dfile.encoding=UTF-8', '-XX:ActiveProcessorCount=4',
    "-Duser.home=$runtimeRoot", "-Drocketmq.home.dir=$mqHome", '-cp', $mqClassPath)
Start-Managed 'mq-nameserver' $javaExe (@('-Xms32m', '-Xmx128m') + $mqCommon + @('org.apache.rocketmq.namesrv.NamesrvStartup', '-c', (Join-Path $runtimeRoot 'config\nameserver.properties'))) $runtimeRoot 9876
Start-Managed 'mq-broker' $javaExe (@('-Xms128m', '-Xmx512m', '-XX:MaxDirectMemorySize=256m',
    '--add-opens=java.base/java.nio=ALL-UNNAMED', '--add-opens=java.base/sun.nio.ch=ALL-UNNAMED',
    '--add-exports=java.base/sun.nio.ch=ALL-UNNAMED') + $mqCommon + @('org.apache.rocketmq.proxy.ProxyStartup',
    '-pm', 'local', '-n', '127.0.0.1:9876', '-bc', (Join-Path $runtimeRoot 'config\broker.properties'),
    '-pc', (Join-Path $runtimeRoot 'config\proxy.json'))) $runtimeRoot 8081

# Wait for real routes after every restart; a listening proxy is not sufficient.
$mqMarker = Join-Path $runtimeRoot 'config\mq-initialized.txt'
# 幂等创建商城付款超时主题和消费组，并验证路由。
& (Join-Path $PSScriptRoot 'initialize-mq.ps1')
if (-not $?) { throw 'RocketMQ initialization failed.' }

$appCommon = @('-Xms64m', '-Dfile.encoding=UTF-8', '-XX:ActiveProcessorCount=4')
if ($UseIdea) {
    $backendPort = 18080
    Write-Host 'Using the IDEA backend on port 18080; no packaged backend will be started.'
} else {
    $backendPort = 8080
    Start-Managed 'backend' $javaExe ($appCommon + @('-Xmx384m', '-jar',
        (Join-Path $backendRoot 'shop-server\target\shop-server-1.0.0-SNAPSHOT-exec.jar'),
        '--spring.profiles.active=local', '--server.address=127.0.0.1', '--server.port=8080',
        '--dash.web.cors-origins=http://localhost:5174,http://127.0.0.1:5174', '--dash.mq.enabled=true')) $backendRoot 8080
}
Start-Managed 'worker' $javaExe ($appCommon + @('-Xmx256m', '-jar',
    (Join-Path $backendRoot 'shop-worker\target\shop-worker-1.0.0-SNAPSHOT.jar'),
    '--spring.profiles.active=local', '--dash.mq.enabled=true')) $backendRoot
$backendUri = "http://127.0.0.1:$backendPort"
$env:SHOP_JAVA_URL = $backendUri
# 栖物模型配置位于 agent/.env；会话与向量索引存放 agent/data/commerce。
$shopAgentRoot = Join-Path $projectRoot 'agent'
# 先等待向量数据库就绪，再让 Agent 初始化索引。已经单独启动的 Qdrant 直接复用。
$qdrant = & (Join-Path $shopAgentRoot 'scripts/start_qdrant_windows.ps1') -PassThru
foreach ($entry in @($managed | Where-Object Name -eq 'qdrant')) {
    if (-not (Test-ManagedProcess $entry)) { [void]$managed.Remove($entry) }
}
if ($qdrant) {
    $managed.Add([pscustomobject]@{
        Name = 'qdrant'; Id = $qdrant.Id; Executable = $qdrant.Path
        StartTimeTicks = $qdrant.StartTime.ToUniversalTime().Ticks; ProjectRoot = $projectRoot
    })
    Save-State
}
# 切换 IDEA/打包实例时，让导购重新读取本次后端地址。
foreach ($entry in @($managed | Where-Object Name -eq 'shop-agent')) {
    if ((Test-ManagedProcess $entry) -and $entry.BackendPort -ne $backendPort) {
        $process = Get-Process -Id $entry.Id
        if ($entry.ProjectRoot -ne $projectRoot -or $process.Path -ne $entry.Executable) {
            throw 'Shop agent ownership did not match.'
        }
        # venv 启动器及其 Python 子进程必须一起退出，才能释放 8011。
        & taskkill.exe /PID $entry.Id /T /F | Out-Null
        if ($LASTEXITCODE) { throw 'Shop agent did not stop.' }
        $process.WaitForExit()
    }
}
Start-Managed 'shop-agent' (Join-Path $shopAgentRoot '.venv\Scripts\python.exe') @(
    '-m', 'uvicorn', 'app.commerce.server:app', '--host', '127.0.0.1', '--port', '8011') $shopAgentRoot 8011
$agentEntry = $managed | Where-Object Name -eq 'shop-agent' | Select-Object -Last 1
$agentEntry | Add-Member -NotePropertyName BackendPort -NotePropertyValue $backendPort -Force
Save-State
& (Join-Path $PSScriptRoot 'start-frontend.ps1') -BackendPort $backendPort -Rebuild:$Rebuild
if (-not $?) { throw 'Nginx frontend startup failed.' }

$waitingForIdea = $false
if ($UseIdea) {
    try {
        $ideaHealth = Invoke-RestMethod "$backendUri/api/health" -TimeoutSec 3
        $waitingForIdea = $ideaHealth.code -ne 'OK' -or $ideaHealth.data.status -ne 'UP'
    } catch { $waitingForIdea = $true }
}
if (-not $waitingForIdea) {
foreach ($healthUrl in @('http://127.0.0.1:5174/api/health', "$backendUri/api/health")) {
    $healthy = $false
    for ($attempt = 0; $attempt -lt 15; $attempt++) {
        try {
            $health = Invoke-RestMethod $healthUrl -TimeoutSec 3
            if ($health.code -eq 'OK' -and $health.data.status -eq 'UP') { $healthy = $true; break }
        } catch {}
        Start-Sleep -Seconds 1
    }
    if (-not $healthy) { throw "Health check failed: $healthUrl" }
}
}
$workerEntry = $managed | Where-Object { $_.Name -eq 'worker' }
if (-not (Test-ManagedProcess $workerEntry)) { throw 'Worker exited during startup.' }
Remove-Item Env:\SPRING_DATASOURCE_PASSWORD
Write-Host ''
if ($waitingForIdea) {
    Write-Host 'Supporting services are ready. Start the IDEA backend (local,idea, port 18080), then refresh http://127.0.0.1:5174/'
} else {
    Write-Host 'Qiwu shop is ready: http://127.0.0.1:5174'
}
Write-Host "Request route: Nginx 5174 -> Backend $backendPort"
Write-Host 'Create your own account on the login page, then sign in with username and password.'
Write-Host "Logs: $logRoot"
Write-Host 'Use stop-local.cmd to stop this project. Database data is retained.'
