param([Parameter(Mandatory=$true)][string]$OperationsDir,[string]$ProbeDirectory,[ValidateSet('Highest','Limited')][string]$RunLevel='Highest')
$ErrorActionPreference='Stop'
$cfg=Get-Content -LiteralPath (Join-Path $OperationsDir 'config.json') -Raw -Encoding UTF8|ConvertFrom-Json
$account=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$name=$cfg.taskName+'-ExcelWorker'
$worker=Join-Path $OperationsDir 'constructor_worker.py'
$executable=$cfg.python
$windowless=Join-Path (Split-Path -Parent $cfg.python) 'pythonw.exe'
if(Test-Path -LiteralPath $windowless){$executable=$windowless}
if(-not $ProbeDirectory -and $executable -eq $cfg.python){throw 'pythonw.exe is required for a windowless persistent worker'}
$arguments='"'+$worker+'" --root "'+$cfg.root+'"'
if($ProbeDirectory){
 $name='NovotentInteractiveProbe-'+[guid]::NewGuid().ToString('N')
 $arguments='"'+$worker+'" --probe "'+$ProbeDirectory+'"'
}
$existing=Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if($existing -and ($existing.Actions.Execute -ne $executable -or $existing.Actions.Arguments -ne $arguments)){throw 'Task belongs to a different installation'}
if($existing -and $existing.State -eq 'Running'){throw 'Worker task is running; wait for the installer to stop the idle worker'}
$action=New-ScheduledTaskAction -Execute $executable -Argument $arguments -WorkingDirectory $OperationsDir
$principal=New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel $RunLevel
$settings=New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$triggers=@(New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1))
if(-not $ProbeDirectory){$triggers+=New-ScheduledTaskTrigger -AtLogOn -User $account}
Register-ScheduledTask -TaskName $name -Action $action -Principal $principal -Settings $settings -Trigger $triggers -Force|Out-Null
Start-ScheduledTask -TaskName $name
if($ProbeDirectory){
 try{
  $deadline=(Get-Date).AddSeconds(120)
  $result=Join-Path $ProbeDirectory 'excel-probe-report.json'
  while(-not(Test-Path -LiteralPath $result)){
   if((Get-Date)-gt $deadline){throw 'Interactive Excel task did not finish its probe'}
   Start-Sleep -Seconds 1
  }
  $probe=Get-Content -LiteralPath $result -Raw -Encoding UTF8|ConvertFrom-Json
  if($probe.status -ne 'excel-background-probe-passed'){throw 'Excel task could not save and reopen a synthetic workbook'}
 }finally{
  Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
  Unregister-ScheduledTask -TaskName $name -Confirm:$false
 }
}else{
 @{taskName=$name;account=$account;requiresLoggedOnSession=$true}|ConvertTo-Json -Compress
}
