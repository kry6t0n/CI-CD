param([string]$ProjectPath='C:\Novotent-release-64d91af')
$ErrorActionPreference='Stop'
$result=[ordered]@{schema=1;kind='read-only Windows deployment preflight';windows=($env:OS -eq 'Windows_NT')}
$root=[IO.Path]::GetFullPath($ProjectPath)
$result.projectExists=Test-Path -LiteralPath $root -PathType Container
$result.pythonExists=Test-Path -LiteralPath (Join-Path $root '.venv\Scripts\python.exe') -PathType Leaf
$result.localEnvironmentExists=Test-Path -LiteralPath (Join-Path $root '.env') -PathType Leaf
$result.productionEnvironmentExists=Test-Path -LiteralPath (Join-Path $root '.env_global') -PathType Leaf
foreach($tool in @('node','git','gh','pg_dump','pg_restore','psql')) {
  $result[$tool+'Available']=[bool](Get-Command $tool -ErrorAction SilentlyContinue)
}
$result.excelRegistered=[bool](Get-Item -LiteralPath 'Registry::HKEY_CLASSES_ROOT\Excel.Application' -ErrorAction SilentlyContinue)
$result.interactiveSession=[Environment]::UserInteractive
$result.freeDiskGB=[math]::Round((Get-PSDrive -Name ([IO.Path]::GetPathRoot($root).Substring(0,1))).Free/1GB,1)
$result.listeningPorts=@(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object LocalPort -in @(3000,987) | Select-Object -ExpandProperty LocalPort -Unique)
# No .env values, process arguments, tokens, account names or business data are exported.
$result | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'vm-readiness.json') -Encoding UTF8
Write-Host 'Read-only report saved: vm-readiness.json'
Write-Host 'No production application, environment or database was modified.'
