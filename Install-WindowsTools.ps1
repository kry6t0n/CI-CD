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
$reasonCode='UNEXPECTED_FAILURE'
trap {
    @{schema=1;status='failed';phase=$phase;reasonCode=$reasonCode;bootstrapCommit=$bootstrapCommit;errorType=$_.Exception.GetType().Name;productionEnabled=$false} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'installation-report.json') -Encoding UTF8
    Write-Host ('Setup stopped at '+$phase+'. Send installation-report.json; production was not enabled.')
    exit 1
}
$bootstrapCommit='local-test'
$manifestPath=Join-Path $PSScriptRoot 'bootstrap-manifest.json'
if(Test-Path -LiteralPath $manifestPath){
    $manifest=Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if($manifest.commit -notmatch '^[0-9a-f]{40}$'){throw 'Invalid bootstrap revision'}
    foreach($file in $manifest.files.PSObject.Properties){
        if($file.Name -match '[\\/:]' -or $file.Name -in @('.','..')){throw 'Invalid bootstrap file name'}
        if((Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $file.Name) -Algorithm SHA256).Hash -ne $file.Value){throw 'Bootstrap kit is incomplete or corrupted'}
    }
    $bootstrapCommit=$manifest.commit
}elseif(-not $SkipDatabaseProbe){throw 'Copy and unpack the entire setup ZIP; bootstrap-manifest.json is missing'}
[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
Add-Type -AssemblyName System.IO.Compression.FileSystem
Add-Type -AssemblyName System.IO.Compression
. (Join-Path $PSScriptRoot 'PostgresArchiveResolver.ps1')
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
    $remote=$null
    if($Archive.StartsWith('https://')){
        if(-not ('Novotent.HttpArchiveStream' -as [type])){Add-Type -IgnoreWarnings -Path (Join-Path $PSScriptRoot 'HttpArchiveStream.cs')}
        Write-Host 'Reading PostgreSQL archive index; temporary network failures are retried.'
        $remote=New-Object Novotent.HttpArchiveStream $Archive
        $zip=[IO.Compression.ZipArchive]::new($remote,[IO.Compression.ZipArchiveMode]::Read,$true)
    }else{$zip=[IO.Compression.ZipFile]::OpenRead($Archive)}
    try{
        foreach($entry in $zip.Entries){
            $include=($Kind -eq 'gh' -and $entry.FullName -in @('bin/gh.exe','LICENSE')) -or
                ($Kind -eq 'pg' -and ($entry.FullName -match '^pgsql/bin/(pg_dump|pg_restore|psql)\.exe$|^pgsql/bin/[^/]+\.dll$|^pgsql/(commandlinetools_3rd_party_licenses|server_license)\.txt$|^pgsql/server_license\.html$|^pgsql/doc/postgresql/html/legalnotice\.html$'))
            if(-not $include){continue}
            if($Kind -eq 'pg'){Write-Host ('Preparing PostgreSQL client: '+$entry.Name)}
            $leaf=[IO.Path]::GetFileName($entry.FullName)
            if($entry.FullName -eq 'pgsql/doc/postgresql/html/legalnotice.html'){$leaf='server_license.html'}
            $out=Join-Path $Target $leaf
            if((Test-Path -LiteralPath $out) -and ((Get-Item -LiteralPath $out).Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Client file must not be a link'}
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry,$out,$true)
        }
    }finally{$zip.Dispose();if($remote){$remote.Dispose()}}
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
        $bundled13=Join-Path $PSScriptRoot 'postgresql-13.23-client-windows-x64.zip'
        if($major -eq 13 -and (Test-Path -LiteralPath $bundled13)){
            $source=Get-PostgresArchiveUrl -Major $major
            $archive=$bundled13
        }elseif($major -eq 13){
            # The current catalog no longer lists 13; its official versioned
            # archive remains available. Use matching clients, not a newer major.
            $source=Get-PostgresArchiveUrl -Major $major
        }else{
            $reasonCode='ARCHIVE_CATALOG_UNAVAILABLE'
            $page=Invoke-WebRequest 'https://www.enterprisedb.com/download-postgresql-binaries' -UseBasicParsing -TimeoutSec 30
            $reasonCode='ARCHIVE_VERSION_NOT_LISTED'
            $source=Get-PostgresArchiveUrl -Major $major -CatalogHtml $page.Content
        }
        if(-not $archive){$archive=$source}
    }elseif(-not $SkipDatabaseProbe){throw 'Custom PostgreSQL archives are permitted only for explicit local testing'}
    $digest=$null
    if(-not $archive.StartsWith('https://')){$digest=(Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash}
    $reasonCode='CLIENT_DOWNLOAD_OR_EXTRACTION_FAILED'
    Extract-ClientFiles $archive $clientDir 'pg'
    $reasonCode='CLIENT_VERSION_CHECK_FAILED'
    foreach($binary in @('pg_dump','pg_restore','psql')){
        $version=& (Join-Path $clientDir ($binary+'.exe')) --version
        if($LASTEXITCODE -ne 0 -or $version -notmatch ('\b'+$major+'\.')){throw 'PostgreSQL client does not match database server major'}
        Write-Host $version
    }
    $checksums=@{};Get-ChildItem -LiteralPath $clientDir -File | ForEach-Object {$checksums[$_.Name]=(Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash}
    $clients+=@{major=$major;directory=$clientDir;archiveSha256=$digest;source=$source;fileSha256=$checksums}
}
$state=@{schema=1;gh=$gh;postgresClients=$clients;productionEnabled=$false;bootstrapCommit=$bootstrapCommit}
$state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $installRoot 'tools.json') -Encoding UTF8
Write-Host 'Tools prepared in a separate directory. Production deployment remains disabled.'
$authorized=$false
$reasonCode='GITHUB_LOGIN_FAILED'
if(-not $SkipLogin){
    # HTTPS login configures Git's credential helper after browser approval.
    # Check Git first, rather than failing after the device flow has completed.
    $phase='git-prerequisite';$reasonCode='GIT_NOT_FOUND'
    if(-not (Get-Command git -ErrorAction SilentlyContinue)){
        $gitDirectory=Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Git\cmd'
        if(Test-Path -LiteralPath (Join-Path $gitDirectory 'git.exe')){$env:PATH=$gitDirectory+';'+$env:PATH}
    }
    if(-not (Get-Command git -ErrorAction SilentlyContinue)){
        Write-Host 'Install Git for Windows with command-line/third-party PATH support, then rerun SETUP-WINDOWS.cmd.'
        throw 'Git for Windows is required before GitHub HTTPS login'
    }
    $reasonCode='GITHUB_LOGIN_FAILED'
    $phase='github-device-login'
    $check=New-Object System.Diagnostics.Process
    $check.StartInfo.FileName=$gh;$check.StartInfo.Arguments='auth status --hostname github.com'
    $check.StartInfo.UseShellExecute=$false;$check.StartInfo.CreateNoWindow=$true
    $check.StartInfo.RedirectStandardOutput=$true;$check.StartInfo.RedirectStandardError=$true
    [void]$check.Start()
    if(-not $check.WaitForExit(20000)){$check.Kill();$check.WaitForExit();throw 'GitHub authorization status check timed out'}
    [void]$check.StandardOutput.ReadToEnd();[void]$check.StandardError.ReadToEnd()
    if($check.ExitCode -ne 0){
        Write-Host 'Complete the GitHub device login yourself in the browser. Do not send the code or a token to chat.'
        & $gh auth login --hostname github.com --git-protocol https --web
        if($LASTEXITCODE -ne 0){throw 'GitHub login was not completed'}
    }
    $authorized=$true
}
$summary=@{schema=1;status='tools-prepared';ghAuthorized=$authorized;postgresClientMajors=@($clients | ForEach-Object major);productionEnabled=$false;bootstrapCommit=$bootstrapCommit}
$summary.freeDiskBytes=(Get-PSDrive -Name ([IO.Path]::GetPathRoot($installRoot).Substring(0,1))).Free
if(Test-Path -LiteralPath $metadata){
    $summary.databaseMetadata=Get-Content -LiteralPath $metadata -Raw -Encoding UTF8 | ConvertFrom-Json
    $databaseBytes=($summary.databaseMetadata.databases | Where-Object readOnly -eq $true | Measure-Object -Property sizeBytes -Sum).Sum
    $summary.conservativeBackupWorkspaceBytes=3*$databaseBytes+1GB
    $summary.backupSpaceSufficient=$summary.freeDiskBytes -ge $summary.conservativeBackupWorkspaceBytes
}
$summary | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'installation-report.json') -Encoding UTF8
Write-Host 'Setup finished. database-metadata.json contains only database versions/sizes.'
