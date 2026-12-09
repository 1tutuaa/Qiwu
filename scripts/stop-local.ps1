$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$runtimeRoot = Join-Path $env:LOCALAPPDATA 'CampusDash'
$stateFile = Join-Path $runtimeRoot 'processes.json'
if (-not (Test-Path -LiteralPath $stateFile)) { Write-Host 'No managed processes found.'; exit 0 }
$entries = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
$remaining = New-Object 'System.Collections.Generic.List[object]'
foreach ($name in @('frontend', 'shop-agent', 'qdrant', 'gateway', 'worker', 'backend', 'mq-broker', 'mq-nameserver', 'redis', 'mysql')) {
    foreach ($entry in @($entries | Where-Object { $_.Name -eq $name })) {
        $process = Get-Process -Id $entry.Id -ErrorAction SilentlyContinue
        if (-not $process -or $process.StartTime.ToUniversalTime().Ticks -ne [long]$entry.StartTimeTicks) { continue }
        if ($entry.ProjectRoot -ne $projectRoot -or $process.Path -ne $entry.Executable) {
            $remaining.Add($entry)
            Write-Warning "Process ownership did not match for $name; left running."
            continue
        }
        if ($name -eq 'frontend') {
            & (Join-Path $PSScriptRoot 'stop-frontend.ps1')
            if (-not $?) { throw 'Frontend shutdown failed.' }
            continue
        } elseif ($name -eq 'mysql') {
            $env:MYSQL_PWD = [Net.NetworkCredential]::new('', (Import-Clixml -LiteralPath (Join-Path $runtimeRoot 'config\mysql-password.xml'))).Password
            & 'D:\mysql\bin\mysqladmin.exe' '--no-defaults' '--ssl-mode=REQUIRED' '--host=127.0.0.1' '--port=3307' '--user=root' shutdown
            Remove-Item Env:\MYSQL_PWD
            if ($LASTEXITCODE) { throw 'MySQL shutdown failed; data process left running.' }
        } elseif ($name -eq 'redis') {
            & (Join-Path $runtimeRoot 'tools\redis-7.4.11\Redis-7.4.11-Windows-x64-msys2\redis-cli.exe') -h '127.0.0.1' -p 6380 shutdown save
            if ($LASTEXITCODE) { throw 'Redis shutdown failed; data process left running.' }
        } elseif ($name -eq 'shop-agent') {
            # Windows venv launcher owns a child interpreter; stop the verified process tree.
            & taskkill.exe /PID $entry.Id /T /F | Out-Null
        } else {
            Stop-Process -Id $entry.Id
        }
        Wait-Process -Id $entry.Id -Timeout 20 -ErrorAction SilentlyContinue
        Write-Host "Stopped $name."
    }
}
ConvertTo-Json -InputObject @($remaining.ToArray()) -Depth 4 | Set-Content -LiteralPath $stateFile -Encoding UTF8
Write-Host 'Qiwu shop stopped. Database and message data are retained.'
