param([Parameter(Mandatory=$true)][string]$Root)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$found = @()
foreach ($process in (Get-CimInstance Win32_Process -Filter "Name='python.exe'")) {
    $line = $process.CommandLine
    if ($line -notmatch 'production_bootstrap\.py') { continue }
    if ($line -match '--config\s+(?:"([^"]+)"|(\S+))') {
        $name = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
        if ((Split-Path -Leaf $name) -ne 'production-config.json') { continue }
        try {
            $cfg = Get-Content -LiteralPath $name -Raw -Encoding UTF8 | ConvertFrom-Json
            if ([IO.Path]::GetFullPath($cfg.root) -eq [IO.Path]::GetFullPath($Root)) {
                $found += Join-Path (Split-Path -Parent $name) 'production-update-report.json'
            }
        } catch { }
    }
}
ConvertTo-Json -InputObject @($found | Select-Object -Unique) -Compress
