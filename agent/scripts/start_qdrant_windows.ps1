param([switch]$PassThru)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$executable = Join-Path $projectRoot 'data/tools/qdrant-v1.19.2/qdrant.exe'
$stateDirectory = Join-Path $projectRoot 'data/qdrant-server'

# 可用官方 Windows 程序代替 Docker，Agent 连接的仍是独立 HTTP 服务。
if (-not (Test-Path -LiteralPath $executable)) {
    throw '请下载 Qdrant v1.19.2 官方 Windows 发行包，将 qdrant.exe 放到 data/tools/qdrant-v1.19.2；也可使用 compose.qdrant.yml。'
}
if (Get-NetTCPConnection -State Listen -LocalPort 6333 -ErrorAction SilentlyContinue) {
    $service = Invoke-RestMethod 'http://127.0.0.1:6333/' -TimeoutSec 2
    if ($service.title -like 'qdrant*') {
        Invoke-RestMethod 'http://127.0.0.1:6333/readyz' -TimeoutSec 5 | Out-Null
        Write-Host "Qdrant 已运行，版本 $($service.version)"
        return
    }
    throw "端口 6333 已被其他服务占用。"
}

New-Item -ItemType Directory -Force -Path $stateDirectory | Out-Null
# Windows 索引内部还有多层目录，避免“项目长路径 + 集合名”超过系统路径限制。
$storageDirectory = Join-Path $env:LOCALAPPDATA 'QiwuQdrant'
$previousStorage = $env:QDRANT__STORAGE__STORAGE_PATH
$previousSnapshots = $env:QDRANT__STORAGE__SNAPSHOTS_PATH
try {
    $env:QDRANT__STORAGE__STORAGE_PATH = Join-Path $storageDirectory 'storage'
    $env:QDRANT__STORAGE__SNAPSHOTS_PATH = Join-Path $storageDirectory 'snapshots'
    $process = Start-Process -FilePath $executable -WorkingDirectory $projectRoot -WindowStyle Hidden `
        -ArgumentList '--config-path qdrant.local.yaml --disable-telemetry' `
        -RedirectStandardOutput (Join-Path $stateDirectory 'stdout.log') `
        -RedirectStandardError (Join-Path $stateDirectory 'stderr.log') -PassThru
} finally {
    $env:QDRANT__STORAGE__STORAGE_PATH = $previousStorage
    $env:QDRANT__STORAGE__SNAPSHOTS_PATH = $previousSnapshots
}
$process.Id | Set-Content -LiteralPath (Join-Path $stateDirectory 'process.pid')
for ($attempt = 0; $attempt -lt 90; $attempt++) {
    Start-Sleep -Milliseconds 500
    if ($process.HasExited) { throw "Qdrant 启动失败，请查看 $stateDirectory 中的日志。" }
    try {
        $service = Invoke-RestMethod 'http://127.0.0.1:6333/' -TimeoutSec 1
        if ($service.title -like 'qdrant*') {
            Invoke-RestMethod 'http://127.0.0.1:6333/readyz' -TimeoutSec 2 | Out-Null
            Write-Host "Qdrant $($service.version) 已启动：http://127.0.0.1:6333，进程 $($process.Id)"
            if ($PassThru) { return $process }
            return
        }
    } catch { }
}
throw "Qdrant 尚未就绪，请查看 $stateDirectory 中的日志。"
