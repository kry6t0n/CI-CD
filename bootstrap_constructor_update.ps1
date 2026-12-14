param([Parameter(Mandatory=$true)][string]$Revision,[string]$Root='C:\NovotentDeploy')
$ErrorActionPreference='Stop'
if($Revision -notmatch '^[0-9a-f]{40}$'){throw 'Immutable toolkit revision required'}
$cfg=Get-Content -LiteralPath (Join-Path $Root 'operations/config.json') -Raw -Encoding UTF8|ConvertFrom-Json
$folder=Join-Path $Root ('constructor-installer-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $folder|Out-Null
$archive=Join-Path $folder 'toolkit.zip'
Invoke-WebRequest -UseBasicParsing -Uri ('https://codeload.github.com/kry6t0n/CI-CD/zip/'+$Revision) -OutFile $archive
Expand-Archive -LiteralPath $archive -DestinationPath $folder
$source=Join-Path $folder ('CI-CD-'+$Revision)
& $cfg.python (Join-Path $source 'update_constructor_backend.py') --root $Root
if($LASTEXITCODE -ne 0){throw 'Constructor updater failed; inspect GitHub delivery status'}
