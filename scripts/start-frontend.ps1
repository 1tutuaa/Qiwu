param(
    [switch]$Rebuild,
    [ValidateRange(0,65535)][int]$BackendPort = 0
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$frontendRoot = Join-Path $projectRoot 'frontend'
$runtimeRoot = Join-Path $env:LOCALAPPDATA 'CampusDash'
$nginxRoot = Join-Path $runtimeRoot 'nginx'
$nginxExe = Join-Path $nginxRoot 'nginx.exe'
$stateFile = Join-Path $runtimeRoot 'processes.json'
$prefix = $nginxRoot.Replace('\','/') + '/'
$managed = New-Object 'System.Collections.Generic.List[object]'
if (Test-Path -LiteralPath $stateFile) {
    $savedEntries = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($entry in $savedEntries) {
        if ($entry) { $managed.Add($entry) }
    }
}

function Save-State {
    ConvertTo-Json -InputObject @($managed.ToArray()) -Depth 4 |
        Set-Content -LiteralPath $stateFile -Encoding UTF8
}

function Test-Owned($Entry) {
    $process = Get-Process -Id $Entry.Id -ErrorAction SilentlyContinue
    return $process -and $process.StartTime.ToUniversalTime().Ticks -eq [long]$Entry.StartTimeTicks `
        -and $process.Path -eq $Entry.Executable -and $Entry.ProjectRoot -eq $projectRoot
}

foreach ($folder in @($nginxRoot, (Join-Path $nginxRoot 'conf'), (Join-Path $nginxRoot 'logs'), (Join-Path $nginxRoot 'html'), (Join-Path $nginxRoot 'temp'))) {
    New-Item -ItemType Directory -Path $folder -Force | Out-Null
}
if (-not (Test-Path -LiteralPath $nginxExe)) {
    $candidates = @($env:QI_WU_NGINX_EXE, 'D:\nginx\nginx-1.28.0\nginx.exe')
    $found = Get-Command nginx.exe -ErrorAction SilentlyContinue
    if ($found) { $candidates += $found.Source }
    $source = @($candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) }) | Select-Object -First 1
    if (-not $source) { throw 'Set QI_WU_NGINX_EXE to the installed nginx.exe, then start again.' }
    $mime = Join-Path (Split-Path $source -Parent) 'conf\mime.types'
    if (-not (Test-Path -LiteralPath $mime)) { throw "Missing Nginx mime.types: $mime" }
    Copy-Item -LiteralPath $source -Destination $nginxExe
    Copy-Item -LiteralPath $mime -Destination (Join-Path $nginxRoot 'conf\mime.types')
}

$indexFile = Join-Path $frontendRoot 'dist\index.html'
$needsBuild = $Rebuild -or -not (Test-Path -LiteralPath $indexFile)
if (-not $needsBuild) {
    $inputs = @(Get-ChildItem -LiteralPath (Join-Path $frontendRoot 'src') -File -Recurse)
    $inputs += @(Get-Item -LiteralPath (Join-Path $frontendRoot 'package.json'), (Join-Path $frontendRoot 'package-lock.json'), (Join-Path $frontendRoot 'index.html'))
    $inputs += @(Get-ChildItem -LiteralPath $frontendRoot -File | Where-Object { $_.Name -match '^(vite\.config\.|tsconfig.*\.json$|\.env)' })
    $builtAt = (Get-Item -LiteralPath $indexFile).LastWriteTimeUtc
    $needsBuild = @($inputs | Where-Object { $_.LastWriteTimeUtc -gt $builtAt }).Count -gt 0
}
if ($needsBuild) {
    Push-Location $frontendRoot
    try {
        if (-not (Test-Path -LiteralPath 'node_modules\vite\bin\vite.js')) {
            & npm.cmd ci --cache (Join-Path $runtimeRoot 'npm-cache') --no-audit --no-fund
            if ($LASTEXITCODE) { throw 'Frontend dependency installation failed.' }
        }
        & npm.cmd run build
        if ($LASTEXITCODE) { throw 'Frontend build failed.' }
    } finally { Pop-Location }
}
if (-not (Test-Path -LiteralPath $indexFile)) { throw 'Frontend dist/index.html is missing.' }
Copy-Item -Path (Join-Path $frontendRoot 'dist\*') -Destination (Join-Path $nginxRoot 'html') -Recurse -Force

$configPath = Join-Path $nginxRoot 'conf\nginx.conf'
$previous = if (Test-Path -LiteralPath $configPath) { [IO.File]::ReadAllText($configPath) } else { $null }
$config = [IO.File]::ReadAllText((Join-Path $frontendRoot 'nginx\nginx.conf'))
if ($BackendPort) {
    $pattern = '(?s)(upstream\s+shop_backend\s*\{\s*server\s+127\.0\.0\.1:)\d+(;)'
    $config = [regex]::Replace($config, $pattern, ('${1}' + $BackendPort + '${2}'))
}
[IO.File]::WriteAllText($configPath, $config, [Text.UTF8Encoding]::new($false))
$running = $null
foreach ($entry in @($managed | Where-Object { $_.Name -eq 'frontend' })) {
    if (Test-Owned $entry) {
        if ($entry.Executable -eq $nginxExe) { $running = Get-Process -Id $entry.Id }
        else {
            Stop-Process -Id $entry.Id
            Wait-Process -Id $entry.Id -Timeout 15 -ErrorAction SilentlyContinue
            [void]$managed.Remove($entry)
        }
    } else {
        $other = Get-Process -Id $entry.Id -ErrorAction SilentlyContinue
        if ($other -and $other.StartTime.ToUniversalTime().Ticks -eq [long]$entry.StartTimeTicks) {
            throw 'Frontend ownership did not match; process was left running.'
        }
        [void]$managed.Remove($entry)
    }
}
Save-State

# Windows PowerShell 5 may turn native stderr into errors; nginx -t reports success there.
$savedPreference = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    $validation = & $nginxExe -p $prefix -c 'conf/nginx.conf' -t 2>&1
    $validationCode = $LASTEXITCODE
} finally { $ErrorActionPreference = $savedPreference }
if ($validationCode -ne 0) {
    if ($null -ne $previous) { [IO.File]::WriteAllText($configPath, $previous, [Text.UTF8Encoding]::new($false)) }
    throw "Nginx configuration failed: $validation"
}

if ($running) {
    & $nginxExe -p $prefix -c 'conf/nginx.conf' -s reload
    if ($LASTEXITCODE) { throw 'Nginx reload failed.' }
    Write-Host "Nginx frontend reloaded (PID $($running.Id))."
} else {
    if (Get-NetTCPConnection -State Listen -LocalPort 5174 -ErrorAction SilentlyContinue) {
        throw 'Port 5174 is occupied by another process.'
    }
    $argumentLine = (@('-p', $prefix, '-c', 'conf/nginx.conf') | ForEach-Object { '"' + $_.Replace('"','\"') + '"' }) -join ' '
    $running = Start-Process -FilePath $nginxExe -ArgumentList $argumentLine -WorkingDirectory $nginxRoot `
        -WindowStyle Hidden -PassThru
    $managed.Add([pscustomobject]@{
        Name='frontend'; Id=$running.Id; Executable=$nginxExe
        StartTimeTicks=$running.StartTime.ToUniversalTime().Ticks; ProjectRoot=$projectRoot
    })
    Save-State
    Write-Host "Started Nginx frontend (PID $($running.Id))."
}
$ready = $false
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    if ($running.HasExited) { throw "Nginx exited. Check $nginxRoot/logs/error.log" }
    try {
        $response = Invoke-WebRequest 'http://127.0.0.1:5174/' -UseBasicParsing -TimeoutSec 2
        if ($response.StatusCode -eq 200 -and $response.Headers['Server'] -match 'nginx') { $ready = $true; break }
    } catch {}
    Start-Sleep -Milliseconds 250
}
if (-not $ready) { throw "Nginx frontend did not become ready. Check $nginxRoot/logs/error.log" }
Write-Host 'Frontend ready: http://127.0.0.1:5174/ (Nginx)'
Write-Host "Nginx config: $configPath"
