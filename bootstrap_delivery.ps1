param([Parameter(Mandatory=$true)][string]$Revision,[Parameter(Mandatory=$true)][string]$Repository,[string]$Root='C:\NovotentDeploy',[switch]$Automatic,[switch]$SourceBuild)
$ErrorActionPreference='Stop'
foreach($name in 'constructor-running.json','constructor-pending.json','maintenance.json'){
 if(Test-Path -LiteralPath (Join-Path $Root "operations/$name")){throw 'Review pending deployment before upgrading the agent'}
}
$heartbeat=Join-Path $Root 'operations/constructor-worker.json'
if((Test-Path -LiteralPath $heartbeat) -and ((Get-Date)-(Get-Item -LiteralPath $heartbeat).LastWriteTime).TotalSeconds -lt 12){
 throw 'Stop the previous idle EXCEL_WORKER_READY worker and wait 15 seconds. Leave the production application open.'
}
if($Revision -notmatch '^[0-9a-f]{40}$'){throw 'Expected immutable toolkit revision'}
$cfg=Get-Content -LiteralPath (Join-Path $Root 'operations/config.json') -Raw -Encoding UTF8|ConvertFrom-Json
$parent=Join-Path $Root ('delivery-install-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $parent|Out-Null
$zip=Join-Path $parent 'source.zip'
Invoke-WebRequest -UseBasicParsing -Uri ('https://codeload.github.com/kry6t0n/CI-CD/zip/'+$Revision) -OutFile $zip
Expand-Archive -LiteralPath $zip -DestinationPath $parent
$source=Join-Path $parent ('CI-CD-'+$Revision)
$arguments=@((Join-Path $source 'install_delivery_agent.py'),'--root',$Root,'--repository',$Repository)
if($Automatic){$arguments+='--automatic'}
if($SourceBuild){$arguments+='--source-build'}
& $cfg.python @arguments
if($LASTEXITCODE -ne 0){throw 'Delivery setup failed; existing application remains running'}
if($Automatic){Write-Output 'AUTOMATIC_MASTER_AGENT_INSTALLED. Excel worker is managed by Task Scheduler in the logged-on Windows session.';return}
& $cfg.python (Join-Path $source 'constructor_worker.py') --root $Root
if($LASTEXITCODE -ne 0){throw 'Interactive Excel worker stopped'}
