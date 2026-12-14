param([Parameter(Mandatory=$true)][string]$Revision,[Parameter(Mandatory=$true)][string]$Repository,[string]$Root='C:\NovotentDeploy')
$ErrorActionPreference='Stop'
if($Revision -notmatch '^[0-9a-f]{40}$'){throw 'Expected immutable toolkit revision'}
$cfg=Get-Content -LiteralPath (Join-Path $Root 'operations/config.json') -Raw -Encoding UTF8|ConvertFrom-Json
$parent=Join-Path $Root ('delivery-install-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $parent|Out-Null
$zip=Join-Path $parent 'source.zip'
Invoke-WebRequest -UseBasicParsing -Uri ('https://codeload.github.com/kry6t0n/CI-CD/zip/'+$Revision) -OutFile $zip
Expand-Archive -LiteralPath $zip -DestinationPath $parent
$source=Join-Path $parent ('CI-CD-'+$Revision)
& $cfg.python (Join-Path $source 'install_delivery_agent.py') --root $Root --repository $Repository
if($LASTEXITCODE -ne 0){throw 'Delivery setup failed; existing application remains running'}
& $cfg.python (Join-Path $source 'constructor_worker.py') --root $Root
if($LASTEXITCODE -ne 0){throw 'Interactive Excel worker stopped'}
