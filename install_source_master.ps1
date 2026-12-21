param([Parameter(Mandatory=$true)][string]$Revision,[ValidatePattern("^[0-9a-f]{40}$")][string]$RetryCommit)
$ErrorActionPreference = 'Stop'
$root = 'C:\NovotentDeploy'
$ops = Join-Path $root 'operations'
$cfg = Get-Content -LiteralPath (Join-Path $ops 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$taskName = $cfg.taskName + '-ExcelWorker'
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
function Confirm-Idle {
    foreach ($name in 'constructor-running.json','constructor-pending.json','maintenance.json') {
        if (Test-Path -LiteralPath (Join-Path $ops $name)) { throw 'Another deployment is active; wait for completion.' }
    }
}
Confirm-Idle
$bootstrap = Join-Path $root 'bootstrap-source-master.ps1'
Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/kry6t0n/CI-CD/$Revision/bootstrap_delivery.ps1" -OutFile $bootstrap
Disable-ScheduledTask -TaskName $taskName | Out-Null
try {
    Confirm-Idle
    Stop-ScheduledTask -TaskName $taskName
    Get-CimInstance Win32_Process | Where-Object {
        $_.Name -like 'python*' -and $_.CommandLine -like '*C:\NovotentDeploy\operations\constructor_worker.py*'
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 15
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File $bootstrap -Revision $Revision -Repository Lumitorus/novotentxslx -Automatic -SourceBuild
    if ($LASTEXITCODE -ne 0) { throw 'Source delivery installation failed.' }
    if ($RetryCommit) {
        Confirm-Idle
        $id = [Convert]::ToInt64($RetryCommit.Substring(0,12),16).ToString()
        $statePath = Join-Path $ops 'delivery-state.json'
        $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
        $entry = $state.runs.PSObject.Properties[$id]
        $report = Get-Content -LiteralPath (Join-Path $ops 'constructor-update-report.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        if (-not $entry -or $entry.Value.status -ne 'update-blocked' -or $entry.Value.commit -ne $RetryCommit -or
            $entry.Value.mode -ne 'application-check' -or $report.requestRunId.ToString() -ne $id -or
            -not $report.safeTerminal -or $report.requestMode -ne 'application-check') {
            throw 'Retry requires a matching blocked preflight and a safe terminal report.'
        }
        $backup = Join-Path $ops ('source-retry-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $backup | Out-Null
        Copy-Item -LiteralPath $statePath -Destination $backup
        $result = Join-Path $ops "constructor-result-$id-application-check.json"
        if (Test-Path -LiteralPath $result) { Move-Item -LiteralPath $result -Destination $backup }
        $state.runs.PSObject.Properties.Remove($id)
        $tempState = Join-Path $backup 'state-next.json'
        [IO.File]::WriteAllText($tempState,($state | ConvertTo-Json -Depth 50),[Text.UTF8Encoding]::new($false))
        [IO.File]::Replace($tempState,$statePath,(Join-Path $backup "state-before-replace.json"))
        Write-Output 'SOURCE_PREFLIGHT_RETRY_QUEUED_BY_MONITOR'
    }
    Write-Output 'SOURCE_MASTER_AGENT_INSTALLED'
} finally {
    Enable-ScheduledTask -TaskName $taskName | Out-Null
    Start-ScheduledTask -TaskName $taskName
}
