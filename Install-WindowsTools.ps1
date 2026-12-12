param(
    [string]$Destination='C:\NovotentDeploy',
    [string]$ProjectPath='C:\Novotent-release-64d91af',
    [switch]$SkipLogin,
    [switch]$SkipDatabaseProbe,
    [int]$TestPostgresMajor=0,
    [string]$PostgresArchive='',
    [string]$GitHubArchive=''
)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$phase='initialization'
trap {
    @{schema=1;status='failed';phase=$phase;errorType=$_.Exception.GetType().Name;productionEnabled=$false} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'installation-report.json') -Encoding UTF8
    Write-Host ('Setup stopped at '+$phase+'. Send installation-report.json; production was not enabled.')
    exit 1
}
[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
Add-Type -AssemblyName System.IO.Compression.FileSystem
$installRoot=[IO.Path]::GetFullPath($Destination).TrimEnd('\')
$project=[IO.Path]::GetFullPath($ProjectPath).TrimEnd('\')
if($installRoot -eq $project -or $installRoot.StartsWith($project+'\',[StringComparison]::OrdinalIgnoreCase)){throw 'Use a separate deployment tools directory'}
New-Item -ItemType Directory -Force -Path $installRoot | Out-Null
if((Get-Item -LiteralPath $installRoot).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Deployment directory must not be a link'}
$space=(Get-PSDrive -Name ([IO.Path]::GetPathRoot($installRoot).Substring(0,1))).Free
if($space -lt 1GB){throw 'At least 1 GB free space is required for tools preparation'}
$tools=Join-Path $installRoot 'tools';New-Item -ItemType Directory -Force -Path $tools | Out-Null
if((Get-Item -LiteralPath $tools).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Tools directory must not be a link'}
$ghArchive=$GitHubArchive
if(-not $ghArchive){$ghArchive=Join-Path $PSScriptRoot 'gh_2.107.0_windows_amd64.zip'}
$expectedGh='C3614688F33174151507C695FECDCF6CB66455106A6C6BCD765D6B1EF71C2135'
if((Get-FileHash -LiteralPath $ghArchive -Algorithm SHA256).Hash -ne $expectedGh){throw 'GitHub CLI archive checksum does not match upstream release digest'}

function Extract-ClientFiles([string]$Archive,[string]$Target,[string]$Kind){
    New-Item -ItemType Directory -Force -Path $Target | Out-Null
    if((Get-Item -LiteralPath $Target).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Client directory must not be a link'}
    $zip=[IO.Compression.ZipFile]::OpenRead($Archive)
    try{
        foreach($entry in $zip.Entries){
            $include=($Kind -eq 'gh' -and $entry.FullName -in @('bin/gh.exe','LICENSE')) -or
                ($Kind -eq 'pg' -and ($entry.FullName -match '^pgsql/bin/(pg_dump|pg_restore|psql)\.exe$|^pgsql/bin/[^/]+\.dll$|^pgsql/(commandlinetools_3rd_party_licenses|server_license)\.txt$'))
            if(-not $include){continue}
            $leaf=[IO.Path]::GetFileName($entry.FullName)
            $out=Join-Path $Target $leaf
            if((Test-Path -LiteralPath $out) -and ((Get-Item -LiteralPath $out).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Client file must not be a link'}
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry,$out,$true)
        }
    }finally{$zip.Dispose()}
}
$ghDir=Join-Path $tools 'gh-2.107.0';Extract-ClientFiles $ghArchive $ghDir 'gh'
$gh=Join-Path $ghDir 'gh.exe'
$phase='github-cli-check'
& $gh --version
if($LASTEXITCODE -ne 0){throw 'GitHub CLI cannot run on this Windows version'}

$metadata=Join-Path $installRoot 'database-metadata.json'
$majors=@()
if(-not $SkipDatabaseProbe){
    $phase='read-only-database-metadata'
    $python=Join-Path $project '.venv\Scripts\python.exe'
    & $python (Join-Path $PSScriptRoot 'windows_db_probe.py') --project $project --output $metadata
    if($LASTEXITCODE -ne 0){throw 'Database metadata probe did not run'}
    $db=Get-Content -LiteralPath $metadata -Raw -Encoding UTF8 | ConvertFrom-Json
    $majors=@($db.databases | Where-Object { $_.readOnly -eq $true } | Select-Object -ExpandProperty major -Unique)
    if(-not $majors.Count){throw 'No read-only database metadata available; see database-metadata.json (no credentials)'}
}elseif($TestPostgresMajor -ge 10){$majors=@($TestPostgresMajor)}

$clients=@()
foreach($major in $majors){
    $phase='postgresql-client-'+$major
    $existing=Join-Path ([Environment]::GetFolderPath('ProgramFiles')) ('PostgreSQL\'+$major+'\bin')
    if(@('pg_dump.exe','pg_restore.exe','psql.exe' | Where-Object {-not (Test-Path -LiteralPath (Join-Path $existing $_))}).Count -eq 0){
        $compatible=$true
        foreach($toolName in @('pg_dump.exe','pg_restore.exe','psql.exe')){
            $toolVersion=& (Join-Path $existing $toolName) --version
            if($LASTEXITCODE -ne 0 -or $toolVersion -notmatch ('\b'+$major+'\.')){$compatible=$false}
        }
        if($compatible){$clients+=@{major=$major;directory=$existing;source='existing installation'};continue}
    }
    $clientDir=Join-Path $tools ('postgresql-'+$major)
    $archive=$PostgresArchive
    $source='local test archive'
    if(-not $archive){
        $page=Invoke-WebRequest 'https://www.enterprisedb.com/download-postgresql-binaries' -UseBasicParsing -TimeoutSec 30
        $pattern='https://get\.enterprisedb\.com/postgresql/postgresql-'+$major+'\.[0-9.]+-[0-9]+-windows-x64-binaries\.zip'
        $urls=@([regex]::Matches($page.Content,$pattern) | ForEach-Object Value | Sort-Object -Unique)
        if($urls.Count -ne 1){throw 'Cannot determine a unique official PostgreSQL client archive for this server major'}
        $source=$urls[0]
        $archive=Join-Path $installRoot ('postgresql-'+$major+'-download.zip')
        Invoke-WebRequest $source -OutFile $archive -UseBasicParsing -TimeoutSec 180
    }elseif(-not $SkipDatabaseProbe){throw 'Custom PostgreSQL archives are permitted only for explicit local testing'}
    $digest=(Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
    Extract-ClientFiles $archive $clientDir 'pg'
    foreach($binary in @('pg_dump','pg_restore','psql')){
        $version=& (Join-Path $clientDir ($binary+'.exe')) --version
        if($LASTEXITCODE -ne 0 -or $version -notmatch ('\b'+$major+'\.')){throw 'PostgreSQL client does not match database server major'}
        Write-Host $version
    }
    $clients+=@{major=$major;directory=$clientDir;archiveSha256=$digest;source=$source}
}
$state=@{schema=1;gh=$gh;postgresClients=$clients;productionEnabled=$false}
$state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $installRoot 'tools.json') -Encoding UTF8
Write-Host 'Tools prepared in a separate directory. Production deployment remains disabled.'
$authorized=$false
if(-not $SkipLogin){
    $phase='github-device-login'
    $check=New-Object System.Diagnostics.Process
    $check.StartInfo.FileName=$gh;$check.StartInfo.Arguments='auth status --hostname github.com'
    $check.StartInfo.UseShellExecute=$false;$check.StartInfo.CreateNoWindow=$true
    $check.StartInfo.RedirectStandardOutput=$true;$check.StartInfo.RedirectStandardError=$true
    [void]$check.Start();[void]$check.StandardOutput.ReadToEnd();[void]$check.StandardError.ReadToEnd();$check.WaitForExit()
    if($check.ExitCode -ne 0){
        Write-Host 'Complete the GitHub device login yourself in the browser. Do not send the code or a token to chat.'
        & $gh auth login --hostname github.com --git-protocol https --web
        if($LASTEXITCODE -ne 0){throw 'GitHub login was not completed'}
    }
    $authorized=$true
}
$summary=@{schema=1;status='tools-prepared';ghAuthorized=$authorized;postgresClientMajors=@($clients | ForEach-Object major);productionEnabled=$false}
if(Test-Path -LiteralPath $metadata){$summary.databaseMetadata=Get-Content -LiteralPath $metadata -Raw -Encoding UTF8 | ConvertFrom-Json}
$summary | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'installation-report.json') -Encoding UTF8
Write-Host 'Setup finished. database-metadata.json contains only database versions/sizes.'
