param([Parameter(Mandatory=$true)][string]$OperationsDir)
$ErrorActionPreference = 'Stop'
$ops = [IO.Path]::GetFullPath($OperationsDir)
$configPath = Join-Path $ops 'config.json'
$cfg = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
$reportPath = Join-Path $ops 'task-install-report.json'
$report = @{ status='task-install-blocked'; productionProcessesStopped=$false; passwordStoredInFiles=$false }
$probeName = 'NovotentExcelProbe-' + [guid]::NewGuid().ToString('N')
$probeRegistered = $false
$pointer = [IntPtr]::Zero
$plainPassword = $null
try {
    $current = [Security.Principal.WindowsIdentity]::GetCurrent()
    $admin = New-Object Security.Principal.WindowsPrincipal($current)
    if (-not $admin.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Administrator required' }
    $expectedArguments = '"' + (Join-Path $ops 'production_watchdog.py') + '" --config "' + $configPath + '"'
    $existingTask = Get-ScheduledTask -TaskName $cfg.taskName -ErrorAction SilentlyContinue
    if ($existingTask) {
        if ($existingTask.Actions.Execute -ne $cfg.python -or $existingTask.Actions.Arguments -ne $expectedArguments) { throw 'Task name belongs to another installation' }
        $previous = Get-Content -LiteralPath $reportPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($previous.excelBackgroundProbe -eq 'excel-background-probe-passed') {
            Start-ScheduledTask -TaskName $cfg.taskName
            $report = @{ status='startup-task-installed'; productionProcessesStopped=$false; passwordStoredInFiles=$false; excelBackgroundProbe=$previous.excelBackgroundProbe; startsWithoutInteractiveLogin=$true; taskName=$cfg.taskName }
            return
        }
    }
    $credential = Get-Credential -UserName $current.Name -Message 'Windows account for startup after reboot. Password stays in Task Scheduler; do not send it in chat.'
    if ($null -eq $credential) { throw 'Credentials cancelled' }
    $account = New-Object Security.Principal.NTAccount($credential.UserName)
    if ($account.Translate([Security.Principal.SecurityIdentifier]).Value -ne $current.User.Value) { throw 'Use the current tested Windows account' }
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($credential.Password)
    $plainPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    $probeFolder = Join-Path $ops $probeName
    New-Item -ItemType Directory -Path $probeFolder | Out-Null
    $probeArguments = '"' + (Join-Path $ops 'production_watchdog.py') + '" --probe-excel "' + $probeFolder + '"'
    $action = New-ScheduledTaskAction -Execute $cfg.python -Argument $probeArguments -WorkingDirectory $ops
    $probeSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $probeName -Action $action -Settings $probeSettings -User $credential.UserName -Password $plainPassword -RunLevel Highest | Out-Null
    $probeRegistered = $true
    Start-ScheduledTask -TaskName $probeName
    $probeReport = Join-Path $probeFolder 'excel-probe-report.json'
    $deadline = (Get-Date).AddSeconds(140)
    while (-not (Test-Path -LiteralPath $probeReport)) {
        if ((Get-Date) -gt $deadline) { throw 'Scheduled Excel probe timed out' }
        Start-Sleep -Seconds 2
    }
    $probe = Get-Content -LiteralPath $probeReport -Raw -Encoding UTF8 | ConvertFrom-Json
    $report.excelProbe = $probe
    $report.excelBackgroundProbe = $probe.status
    $cfg | Add-Member -NotePropertyName allowApplicationStart -NotePropertyValue ($probe.status -eq 'excel-background-probe-passed') -Force
    $cfg | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $configPath -Encoding UTF8
    $taskName = $cfg.taskName
    $arguments = '"' + (Join-Path $ops 'production_watchdog.py') + '" --config "' + $configPath + '"'
    $existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($existing) {
        if ($existing.Actions.Execute -ne $cfg.python -or $existing.Actions.Arguments -ne $arguments) { throw 'Task name belongs to another installation' }
    }
    $action = New-ScheduledTaskAction -Execute $cfg.python -Argument $arguments -WorkingDirectory $ops
    $triggers = @( (New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -AtLogOn -User $credential.UserName) )
    $taskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $taskSettings -User $credential.UserName -Password $plainPassword -RunLevel Highest -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    $report.status = if ($cfg.allowApplicationStart) { 'startup-task-installed' } else { 'monitor-task-installed' }
    $report.taskName = $taskName
    $report.startsWithoutInteractiveLogin = [bool]$cfg.allowApplicationStart
} catch {
    $report.errorType = $_.Exception.GetType().Name
    Write-Host 'Setup stopped. Current production was not stopped. Send operations-install-report.json.'
} finally {
    if ($probeRegistered) {
        # Only this generated probe task is removed; no application or Excel is killed.
        Stop-ScheduledTask -TaskName $probeName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $probeName -Confirm:$false -ErrorAction SilentlyContinue
        & $cfg.python (Join-Path $ops 'production_watchdog.py') --cleanup-probe $probeFolder *> $null
    }
    $plainPassword = $null
    if ($pointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $reportPath -Encoding UTF8
}
