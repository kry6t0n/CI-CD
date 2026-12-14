param([Parameter(Mandatory=$true)][string]$TaskName)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$boot=(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')
$task=Get-ScheduledTask -TaskName $TaskName
@{boot=$boot;taskState=[string]$task.State;startupTrigger=(@($task.Triggers | Where-Object {$_.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger'}).Count -gt 0);logonType=[string]$task.Principal.LogonType} | ConvertTo-Json -Compress
