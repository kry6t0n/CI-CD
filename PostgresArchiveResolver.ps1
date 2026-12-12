function Get-PostgresArchiveUrl([int]$Major,[string]$CatalogHtml='') {
    if($Major -eq 13){
        # Versioned official archive: no dependency on the current download catalog.
        return 'https://get.enterprisedb.com/postgresql/postgresql-13.23-1-windows-x64-binaries.zip'
    }
    $pattern='https://get\.enterprisedb\.com/postgresql/postgresql-'+$Major+'\.[0-9.]+-[0-9]+-windows-x64-binaries\.zip'
    $urls=@([regex]::Matches($CatalogHtml,$pattern) | ForEach-Object Value | Sort-Object -Unique)
    if($urls.Count -ne 1){throw 'Cannot determine a unique official PostgreSQL client archive for this server major'}
    return $urls[0]
}
