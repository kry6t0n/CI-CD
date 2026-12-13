param([string]$LinkPath,[string]$TargetPath,[string]$Workspace)
$ErrorActionPreference='Stop'
$base=[IO.Path]::GetFullPath($Workspace).TrimEnd('\')
$link=[IO.Path]::GetFullPath($LinkPath)
$target=[IO.Path]::GetFullPath($TargetPath)
if(-not (Test-Path -LiteralPath (Join-Path $base '.production-bootstrap-only'))){throw 'Unmarked workspace'}
if(-not $link.StartsWith($base+'\',[StringComparison]::OrdinalIgnoreCase)){throw 'Link outside workspace'}
if(Test-Path -LiteralPath $link){throw 'Link path already exists'}
$item=Get-Item -LiteralPath $target
if(-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Expected real target directory'}
New-Item -ItemType Junction -Path $link -Target $target | Out-Null
