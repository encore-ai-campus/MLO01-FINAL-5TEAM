# Use an existing API image matching requirements.txt. Read-only source, no host ports.
param(
    [Parameter(Mandatory=$true)][string]$ApiImage,
    [switch]$Regression
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$network = 'compat-' + [guid]::NewGuid().ToString('N')
$started = @()

function Invoke-TestDocker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker $($args[0]) failed ($LASTEXITCODE)" }
}

$tests = @('test_compatibility')
if ($Regression) {
    $tests += @('test_conversion_bundle','test_paired_selection','test_ranking_selection',
                'test_request_bundle','test_fallback_popularity','test_conversion_request_worker',
                'test_prediction_feedback','test_serving_runtime','test_screen_state',
                'test_conversion_pg_coupon','test_conversion_pg_failover')
}
Invoke-TestDocker network create --internal $network | Out-Null
try {
    $argsCommon = @('run','--rm','--pull','never','--network',$network)
    $pg = Invoke-TestDocker @argsCommon -d --network-alias pg --tmpfs /var/lib/postgresql/data `
        -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=compat postgres:16-alpine
    $started += $pg
    if ($Regression) {
        $pg2 = Invoke-TestDocker @argsCommon -d --network-alias pg2 --tmpfs /var/lib/postgresql/data `
            -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=compat postgres:16-alpine
        $started += $pg2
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
        docker exec $broker sh -c '/opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 --list >/dev/null 2>&1'
    } while ($LASTEXITCODE)
    Invoke-TestDocker @argsCommon -v "${root}:/repo:ro" -w /repo/web/recommendation_api `
        --tmpfs '/run/secrets:rw,mode=1777' `
        -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/repo:/repo/web:/repo/data-pipeline:/repo/data-pipeline/data06 `
        -e PG_FAILOVER_HOST_A=pg -e PG_FAILOVER_HOST_B=pg2 `
        -e COMPAT_TEST_LOCAL=1 -e COMPAT_TEST_KAFKA=kafka:9092 -e CONVERSION_TEST_DSN=postgresql://postgres@pg/compat `
        $ApiImage sh -ec 'cat /proc/sys/kernel/random/uuid > /run/secrets/recommendation_token; exec env -u PROMETHEUS_MULTIPROC_DIR python -m unittest $@' run @tests
} finally {
    foreach ($id in $started) { docker stop -t 3 $id | Out-Null }
    docker network rm $network | Out-Null
}
