param([Parameter(Mandatory=$true)][string]$OperationsDir)
$ErrorActionPreference='Stop'
$cfg=Get-Content -LiteralPath (Join-Path $OperationsDir 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$task=Get-ScheduledTask -TaskName $cfg.taskName
if ($task.Actions.Execute -ne $cfg.python -or $task.Actions.Arguments -notlike ('*'+(Join-Path $OperationsDir 'production_watchdog.py')+'*')) {throw 'Unexpected supervisor task'}
Stop-ScheduledTask -TaskName $cfg.taskName
Start-Sleep -Seconds 2
Start-ScheduledTask -TaskName $cfg.taskName
