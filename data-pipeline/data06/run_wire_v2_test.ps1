param([string]$Output = 'data/wire-v2-194/new-run')

$ErrorActionPreference = 'Stop'
$model = Split-Path $PSScriptRoot -Parent
$workspace = Split-Path $model -Parent
$target = Join-Path $model $Output
$deps = Join-Path $workspace '.deps/fallback-s3'
$sharedLibs = Join-Path $model 'libs'
if (!(Test-Path $sharedLibs)) { $sharedLibs = Join-Path $workspace 'libs' }
if (Test-Path $target) { throw 'Use a new output directory for each test' }
if (!(Test-Path $deps)) { throw 'Provide the local boto3 runtime in .deps/fallback-s3' }
if (!(Test-Path $sharedLibs)) { throw 'Provide the shared ML input package in libs' }
New-Item -ItemType Directory $target | Out-Null

# Start S3Mock on the same isolated development network as the existing local Kafka.
docker run -d --name wire-v2-s3 --network mlo-recent-actions-19-2_default adobe/s3mock:4.9.0
if ($LASTEXITCODE) { throw 'Start wire-v2-s3 only once or remove its stopped test container before rerunning' }
try {
    docker run --rm --name wire-v2-verify --network mlo-recent-actions-19-2_default `
        -v "${model}/data06:/code:ro" -v "${model}/data09:/data09:ro" `
        -v "${sharedLibs}:/code/libs:ro" `
        -v "${deps}:/boto:ro" -v "${target}:/results" -v mlo-data06-cluster_state:/state `
        -e SPARK_LOCAL_IP=127.0.0.1 -e PYTHONPATH=/code:/data09:/boto:/opt/data06-python `
        --entrypoint /opt/spark/bin/spark-submit mlo-data06-split-spark:4.2.0 `
        --master 'local[2]' --driver-memory 768m --conf spark.jars.ivy=/state/ivy `
        --conf spark.jars.ivySettings=/code/ivy.xml --packages io.delta:delta-spark_2.13:4.4.1 `
        /code/verify_wire_v2.py *> (Join-Path $target 'verify.log')
    if ($LASTEXITCODE) { throw "Read the validation log in $target" }
    Get-Content (Join-Path $target 'verification.json')
} finally {
    docker stop wire-v2-s3 | Out-Null
    docker rm wire-v2-s3 | Out-Null
}
