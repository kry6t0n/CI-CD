param([Parameter(Mandatory=$true)][string]$Revision)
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
    Write-Output 'SOURCE_MASTER_AGENT_INSTALLED'
} finally {
    Enable-ScheduledTask -TaskName $taskName | Out-Null
    Start-ScheduledTask -TaskName $taskName
}
