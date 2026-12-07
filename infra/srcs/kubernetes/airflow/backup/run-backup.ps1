$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$workspace = 'C:\Users\Playdata\Documents\ChatGPT\final_project'
$python = 'C:\Users\Playdata\AppData\Local\Python\pythoncore-3.12-64\python.exe'
$sshTools = 'C:\Program Files\Git\usr\bin'

if ([Security.Principal.WindowsIdentity]::GetCurrent().Name -ine 'DESKTOP-TTAAHQ4\Playdata') {
    throw 'Unexpected backup account'
}
Set-Location -LiteralPath $workspace
# The Windows OpenSSH client stalls on piped Python input in a server-side SSH session.
if (!(Test-Path -LiteralPath (Join-Path $sshTools 'ssh.exe'))) { throw 'Git SSH is required' }
$env:Path = "$sshTools;$env:Path"
switch -CaseSensitive ($env:SSH_ORIGINAL_COMMAND) {
    'validate' {
        & $python rustfs-d-backup/run_once.py --validate-only
        exit $LASTEXITCODE
    }
    'alert-test' {
        [Console]::Error.WriteLine('Requested notification test. Backup was not started.')
        exit 42
    }
    'backup' { }
    default { throw 'Unsupported backup action' }
}

$report = Join-Path $workspace 'rustfs-d-backup/scripts/verification.json'
$started = [DateTime]::UtcNow
& $python rustfs-d-backup/run_once.py | Out-Null
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$file = Get-Item -LiteralPath $report
if ($file.LastWriteTimeUtc -lt $started) { throw 'No verification report from this execution' }
$result = Get-Content -LiteralPath $report -Raw -Encoding UTF8 | ConvertFrom-Json
if ($result.passed -isnot [bool] -or !$result.passed -or !$result.snapshot_id) {
    throw 'Snapshot or restore verification failed'
}
[ordered]@{
    passed = $true
    snapshot_id = $result.snapshot_id
    backup = $result.backup
    verified_utc = $file.LastWriteTimeUtc.ToString('o')
} | ConvertTo-Json -Compress
