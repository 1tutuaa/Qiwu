param([switch]$ValidateOnly)
$ErrorActionPreference = 'Stop'
$runtimeRoot = Join-Path $env:LOCALAPPDATA 'CampusDash'
$mqHome = Join-Path $runtimeRoot 'tools\rocketmq-all-5.3.1-bin-release'
$javaExe = Join-Path $runtimeRoot 'tools\jdk-21.0.12.1+1\bin\java.exe'
$env:ROCKETMQ_HOME = $mqHome
$adminLog = Join-Path $runtimeRoot 'logs\mq-initialize.log'
function Invoke-MqAdmin([string[]]$AdminArguments) {
    $output = & $javaExe '-Xmx128m' '-XX:ActiveProcessorCount=2' "-Duser.home=$runtimeRoot" `
        '-cp' "$mqHome\conf;$mqHome\lib\*" 'org.apache.rocketmq.tools.command.MQAdminStartup' @AdminArguments 2>&1
    $result = $LASTEXITCODE
    $output | Out-File -LiteralPath $adminLog -Append -Encoding UTF8
    if ($result -ne 0 -or ($output -match '\[error\]|Exception|Caused by:')) {
        throw "RocketMQ admin failed: $($AdminArguments[0]). See $adminLog"
    }
    return ($output -join "`n")
}
$deadline = (Get-Date).AddSeconds(60)
do {
    $cluster = Invoke-MqAdmin @('clusterList', '-n', '127.0.0.1:9876')
    if ($cluster -match '(?m)^DefaultCluster\s+\S+\s+0\s+127\.0\.0\.1:10911') { break }
    if ((Get-Date) -gt $deadline) { throw 'Broker did not register with NameServer.' }
    Start-Sleep -Seconds 1
} while ($true)
$topics = @{ 'shop-payment-timeout' = 'DELAY'; 'shop-flash-build' = 'NORMAL' }
if (-not $ValidateOnly) {
foreach ($topic in $topics.Keys) {
    [void](Invoke-MqAdmin @('updateTopic', '-n', '127.0.0.1:9876', '-c', 'DefaultCluster', '-t', $topic, '-a', ('+message.type=' + $topics[$topic])))
}
[void](Invoke-MqAdmin @('updateTopic','-n','127.0.0.1:9876','-c','DefaultCluster','-t','%DLQ%shop-flash-build-worker','-r','1','-w','1','-p','6'))
[void](Invoke-MqAdmin @('updateSubGroup','-n','127.0.0.1:9876','-c','DefaultCluster','-g','shop-flash-build-worker','-r','3'))
foreach ($group in @('shop-payment-timeout-consumer','shop-flash-review-worker')) {
    [void](Invoke-MqAdmin @('updateSubGroup', '-n', '127.0.0.1:9876', '-c', 'DefaultCluster', '-g', $group))
}
}
foreach ($topic in (@($topics.Keys) + '%DLQ%shop-flash-build-worker')) {
    $route = Invoke-MqAdmin @('topicRoute', '-n', '127.0.0.1:9876', '-t', $topic)
    if ($route -notmatch '127\.0\.0\.1:10911' -or $route -notmatch '"writeQueueNums"\s*:\s*[1-9]') {
        throw "Topic route is missing: $topic"
    }
}
Get-Date -Format o | Set-Content -LiteralPath (Join-Path $runtimeRoot 'config\mq-initialized.txt')
Write-Host 'RocketMQ: payment timeout, flash order and review routes are ready.'
