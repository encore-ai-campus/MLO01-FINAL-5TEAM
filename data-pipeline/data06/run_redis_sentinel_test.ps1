param([string]$Output = 'data/week3-sentinel')

$ErrorActionPreference = 'Stop'
$project = 'mlo-sentinel-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
$spec = Join-Path $PSScriptRoot 'compose.sentinel-test.yaml'
$container = "$project-verify"
$outputDir = New-Item -ItemType Directory -Force -Path $Output

docker compose -p $project -f $spec config -q
if ($LASTEXITCODE) { throw 'Compose config invalid' }

try {
    docker compose -p $project -f $spec up -d primary replica sentinel-1 sentinel-2 sentinel-3
    if ($LASTEXITCODE) { throw 'Sentinel stack failed to start' }
    docker compose -p $project -f $spec run -d --no-deps --name $container -e SPARK_LOCAL_IP=127.0.0.1 verify
    if ($LASTEXITCODE) { throw 'Verification launch failed' }
    $ready = $false
    for ($attempt = 0; $attempt -lt 110; $attempt++) {
        $log = docker logs $container 2>&1 | Out-String
        if ($log -match 'SENTINEL_READY') { $ready = $true; break }
        if ((docker inspect --format '{{.State.Running}}' $container) -eq 'false') { break }
        Start-Sleep -Milliseconds 500
    }
    if (!$ready) { throw 'Verification did not reach the failover boundary' }
    $stopRequested = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    docker compose -p $project -f $spec kill -s KILL primary
    if ($LASTEXITCODE) { throw 'Initial primary did not stop' }
    $status = docker wait $container
    $log = docker logs $container 2>&1 | Out-String
    $line = $log -split '\r?\n' | Where-Object {$_ -match '^SENTINEL_RESULT '} | Select-Object -Last 1
    if ($status -ne '0' -or !$line) { throw "Verification failed with exit code $status" }
    $report = $line.Substring('SENTINEL_RESULT '.Length) | ConvertFrom-Json
    $report | Add-Member -NotePropertyName 'test_project' -NotePropertyValue $project
    $report | Add-Member -NotePropertyName 'stop_request_to_reconnect_seconds' -NotePropertyValue (($report.reconnected_at_ms - $stopRequested) / 1000)
    $report | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $outputDir.FullName 'verification.json') -Encoding utf8
    $report
} finally {
    if (docker container inspect $container --format '{{.Id}}' 2>$null) {
        docker logs $container 2>&1 | Out-String | Set-Content -LiteralPath (Join-Path $outputDir.FullName 'verify.log') -Encoding utf8
        docker rm $container | Out-Null
    }
    docker compose -p $project -f $spec logs --no-color sentinel-1 sentinel-2 sentinel-3 |
        Set-Content -LiteralPath (Join-Path $outputDir.FullName 'sentinel.log') -Encoding utf8
    docker compose -p $project -f $spec down
}
