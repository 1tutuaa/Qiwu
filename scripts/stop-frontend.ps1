$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$runtimeRoot = Join-Path $env:LOCALAPPDATA 'CampusDash'
$stateFile = Join-Path $runtimeRoot 'processes.json'
if (-not (Test-Path -LiteralPath $stateFile)) { return }
$entries = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
$remaining = New-Object 'System.Collections.Generic.List[object]'
foreach ($entry in $entries) {
    if ($entry.Name -ne 'frontend') { $remaining.Add($entry); continue }
    $process = Get-Process -Id $entry.Id -ErrorAction SilentlyContinue
    if (-not $process -or $process.StartTime.ToUniversalTime().Ticks -ne [long]$entry.StartTimeTicks) { continue }
    if ($entry.ProjectRoot -ne $projectRoot -or $process.Path -ne $entry.Executable) { throw 'Frontend ownership check failed.' }
    if ([IO.Path]::GetFileName($entry.Executable) -eq 'nginx.exe') {
        $prefix = (Join-Path $runtimeRoot 'nginx').Replace('\','/') + '/'
        & $entry.Executable -p $prefix -c 'conf/nginx.conf' -s quit
        if ($LASTEXITCODE) { throw 'Nginx graceful shutdown failed.' }
    } else { Stop-Process -Id $entry.Id }
    if (-not $process.WaitForExit(20000)) { throw 'Frontend shutdown timed out.' }
    Write-Host 'Frontend stopped.'
}
ConvertTo-Json -InputObject @($remaining.ToArray()) -Depth 4 | Set-Content -LiteralPath $stateFile -Encoding UTF8
