$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
python -m unittest -v test_deploykit
if ($LASTEXITCODE -ne 0) { throw 'Pilot tests failed' }
python demo.py
if ($LASTEXITCODE -ne 0) { throw 'Pilot demo failed' }
