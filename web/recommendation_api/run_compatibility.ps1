# Use an existing API image matching requirements.txt. Read-only source, no host ports.
param(
    [Parameter(Mandatory=$true)][string]$ApiImage,
    [switch]$Regression,
    [switch]$LoadProbe,
    [switch]$SeparateRecommendationWorker,
    [ValidateRange(1, 300)][int]$PhaseSeconds = 3
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$network = 'compat-' + [guid]::NewGuid().ToString('N')
$started = @()

function Invoke-TestDocker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker $($args[0]) failed ($LASTEXITCODE)" }
}

function Get-ProbeRejections([string[]]$Lines, [int]$Expected) {
    # 53300 is too_many_connections. A missing or partial log is not evidence of zero.
    $counts = @()
    $count = $null
    foreach ($line in $Lines) {
        if ($line -match '^probe-00000 LOG:\s+probe-begin$') {
            if ($null -ne $count) { return }
            $count = 0
        } elseif ($line -match '^probe-00000 LOG:\s+probe-end$') {
            if ($null -eq $count) { return }
            $counts += $count
            $count = $null
        } elseif ($null -ne $count -and $line -match '^probe-53300 FATAL:') {
            $count++
        }
    }
    if ($null -eq $count -and $counts.Count -eq $Expected) { $counts }
}

$extraEnv = @()
$tests = @('test_compatibility')
if ($SeparateRecommendationWorker -and -not $LoadProbe) { throw 'Use -SeparateRecommendationWorker with -LoadProbe.' }
if ($LoadProbe) {
    if ($Regression) { throw 'Run the load probe separately from regression tests.' }
    $tests = @('test_load_probe', 'test_load_probe_local.ProbeReportTests', 'test_load_probe_local.Local.test_mixed')
    $extraEnv = @('-e','REC_FEATURE_REDIS_URL=redis://cache:6379','-e','REC_MAX_RECOMMENDATIONS_PER_POD=64',
                  '-e','REC_MAX_PERSONALIZED_INFLIGHT=5','-e','REC_RANK_CONCURRENCY=1','-e','WEB_CONCURRENCY=1',
                  '-e',"PROBE_PHASE_SECONDS=$PhaseSeconds")
    if ($SeparateRecommendationWorker) {
        $extraEnv += @('-e','PROBE_SEPARATE_RECOMMENDATIONS=1')
    }
}
if ($Regression) {
    $tests += @('test_conversion_bundle','test_paired_selection','test_ranking_selection',
                'test_request_bundle','test_fallback_popularity','test_conversion_request_worker',
                'test_prediction_feedback','test_serving_runtime','test_screen_state',
                'test_conversion_pg_coupon','test_conversion_pg_failover')
}
Invoke-TestDocker network create --internal $network | Out-Null
try {
    $argsCommon = @('run','--rm','--pull','never','--network',$network)
    $pgArgs = @()
    if ($LoadProbe) { $pgArgs = @('-c', 'log_line_prefix=probe-%e ') }
    $pg = Invoke-TestDocker @argsCommon -d --network-alias pg --tmpfs /var/lib/postgresql/data `
        -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=compat postgres:16-alpine @pgArgs
    $started += $pg
    if ($Regression) {
        $pg2 = Invoke-TestDocker @argsCommon -d --network-alias pg2 --tmpfs /var/lib/postgresql/data `
            -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=compat postgres:16-alpine
        $started += $pg2
    }
    if ($LoadProbe) {
        $cache = Invoke-TestDocker @argsCommon -d --network-alias cache redis:8.2-alpine
        $started += $cache
    }
    $broker = Invoke-TestDocker @argsCommon -d --network-alias kafka `
        -e KAFKA_NODE_ID=1 -e 'KAFKA_PROCESS_ROLES=broker,controller' `
        -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@kafka:9093 -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER `
        -e KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL `
        -e 'KAFKA_LISTENERS=INTERNAL://0.0.0.0:9092,CONTROLLER://0.0.0.0:9093' `
        -e KAFKA_ADVERTISED_LISTENERS=INTERNAL://kafka:9092 `
        -e 'KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=INTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT' `
        -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 -e KAFKA_NUM_PARTITIONS=1 `
        -e KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0 -e KAFKA_AUTO_CREATE_TOPICS_ENABLE=true `
        -e KAFKA_HEAP_OPTS=-Xmx512m apache/kafka:4.0.0
    $started += $broker
    $deadline = (Get-Date).AddMinutes(2)
    do {
        if ((Get-Date) -gt $deadline) {throw 'Test services did not become ready'}
        Start-Sleep -Seconds 2
        docker exec $pg pg_isready -h 127.0.0.1 -U postgres -d compat | Out-Null
        if ($LASTEXITCODE) {continue}
        if ($Regression) {
            docker exec $pg2 pg_isready -h 127.0.0.1 -U postgres -d compat | Out-Null
            if ($LASTEXITCODE) {continue}
        }
        if ($LoadProbe) {
            docker exec $cache redis-cli ping | Out-Null
            if ($LASTEXITCODE) {continue}
        }
        docker exec $broker sh -c '/opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 --list >/dev/null 2>&1'
    } while ($LASTEXITCODE)
    $result = $null
    & docker @argsCommon -v "${root}:/repo:ro" -w /repo/web/recommendation_api `
        --tmpfs '/run/secrets:rw,mode=1777' `
        -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/repo:/repo/web:/repo/data-pipeline:/repo/data-pipeline/data06 `
        -e PG_FAILOVER_HOST_A=pg -e PG_FAILOVER_HOST_B=pg2 `
        -e COMPAT_TEST_LOCAL=1 -e COMPAT_TEST_KAFKA=kafka:9092 -e CONVERSION_TEST_DSN=postgresql://postgres@pg/compat `
        @extraEnv $ApiImage sh -ec 'cat /proc/sys/kernel/random/uuid > /run/secrets/recommendation_token; exec env -u PROMETHEUS_MULTIPROC_DIR python -m unittest $@' run @tests |
        ForEach-Object {
            if ($LoadProbe -and $_.StartsWith('RESULT ')) {
                $result = $_.Substring(7) | ConvertFrom-Json
            } else {
                $_
            }
        }
    # Preserve the test status before docker logs changes LASTEXITCODE.
    $testExit = $LASTEXITCODE
    if ($null -ne $result) {
        $log = docker logs $pg 2>&1
        if ($LASTEXITCODE -eq 0) {
            $counts = @(Get-ProbeRejections $log $result.phases.Count)
            for ($i = 0; $i -lt $counts.Count; $i++) {
                $result.phases[$i].db_connection_rejections = $counts[$i]
            }
        }
        'RESULT ' + ($result | ConvertTo-Json -Depth 12 -Compress)
    }
    if ($testExit -ne 0) { throw "Docker run failed ($testExit)" }
    if ($LoadProbe -and $null -eq $result) { throw 'Missing load probe result.' }
    if ($LoadProbe -and ($result.phases.db_connection_rejections -gt 0)) {
        throw 'PostgreSQL rejected connections during the load probe.'
    }
} finally {
    foreach ($id in $started) { docker stop -t 3 $id | Out-Null }
    docker network rm $network | Out-Null
}
