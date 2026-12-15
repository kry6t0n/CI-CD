param([Parameter(Mandatory=$true)][string]$Runtime,[Parameter(Mandatory=$true)][string]$OperationsDir,[ValidateSet('inspect','stop','stop-if-owned','monitor-stop','monitor-start')][string]$Action='inspect')
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
$cfg=Get-Content -LiteralPath (Join-Path $OperationsDir 'config.json') -Raw -Encoding UTF8|ConvertFrom-Json
if($Action -like 'monitor-*') {
 $task=Get-ScheduledTask -TaskName $cfg.taskName
 if($task.Actions.Execute -ne $cfg.python -or $task.Actions.Arguments -notlike ('*'+(Join-Path $OperationsDir 'production_watchdog.py')+'*')){throw 'Unexpected monitor task'}
 if($Action -eq 'monitor-stop'){Stop-ScheduledTask -TaskName $cfg.taskName}else{Start-ScheduledTask -TaskName $cfg.taskName}
 return
}
$expected=Join-Path ([IO.Path]::GetFullPath($Runtime)) 'scripts\start-production-static.js'
$processes=@(Get-CimInstance Win32_Process -Filter "Name='node.exe'" | Where-Object {$_.CommandLine -and $_.CommandLine.Replace('/','\').Contains($expected)})
if($processes.Count -eq 0 -and $Action -eq 'stop-if-owned'){
 if(@(Get-NetTCPConnection -State Listen -LocalPort 3000,987 -ErrorAction SilentlyContinue).Count){throw 'Unknown processes occupy application ports'}
 return
}
if($processes.Count -ne 1){throw 'Expected one known application launcher'}
if($Action -eq 'inspect'){@{launcherFound=$true;processId=$processes[0].ProcessId}|ConvertTo-Json -Compress;return}
$deadline=(Get-Date).AddSeconds(60);$quiet=0
while($quiet -lt 2){
 $connections=@(Get-NetTCPConnection -State Established -LocalPort 987 -ErrorAction SilentlyContinue)
 if($connections.Count -eq 0){$quiet++}else{$quiet=0}
 if((Get-Date)-gt $deadline){throw 'Backend is busy; working processes were not stopped'}
 Start-Sleep -Seconds 1
}
$current=Get-CimInstance Win32_Process -Filter "ProcessId=$($processes[0].ProcessId)"
if($current.CreationDate -ne $processes[0].CreationDate -or $current.CommandLine -ne $processes[0].CommandLine){throw 'Launcher identity changed'}
& taskkill.exe /PID $current.ProcessId /T /F | Out-Null
if($LASTEXITCODE -ne 0){throw 'Launcher could not be stopped'}
