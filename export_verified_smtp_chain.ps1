param([Parameter(Mandatory=$true)][string]$HostName,[Parameter(Mandatory=$true)][int]$Port,[Parameter(Mandatory=$true)][string]$OutputPath)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
$tcp=$null;$stream=$null;$chain=$null
$result=@{windowsChainVerified=$false;systemTrustChanged=$false}
try {
    $tcp=New-Object Net.Sockets.TcpClient
    if(-not $tcp.ConnectAsync($HostName,$Port).Wait(15000)){throw 'Connection timeout'}
    $tcp.ReceiveTimeout=15000;$tcp.SendTimeout=15000
    # Default validation: no certificate callback or verification bypass.
    $stream=New-Object Net.Security.SslStream($tcp.GetStream(),$false)
    $stream.AuthenticateAsClient($HostName)
    $cert=New-Object Security.Cryptography.X509Certificates.X509Certificate2($stream.RemoteCertificate)
    $chain=New-Object Security.Cryptography.X509Certificates.X509Chain
    $chain.ChainPolicy.RevocationMode=[Security.Cryptography.X509Certificates.X509RevocationMode]::NoCheck
    if(-not $chain.Build($cert)){throw 'Windows certificate chain is not trusted'}
    $pem=''
    foreach($element in $chain.ChainElements){
        $encoded=[Convert]::ToBase64String($element.Certificate.RawData,[Base64FormattingOptions]::InsertLineBreaks)
        $pem+="-----BEGIN CERTIFICATE-----`r`n$encoded`r`n-----END CERTIFICATE-----`r`n"
    }
    [IO.File]::WriteAllText($OutputPath,$pem,[Text.Encoding]::ASCII)
    $result.windowsChainVerified=$true;$result.certificates=$chain.ChainElements.Count
} catch { $result.errorType=$_.Exception.GetType().Name }
finally {if($stream){$stream.Dispose()};if($tcp){$tcp.Dispose()};if($chain){$chain.Dispose()}}
$result|ConvertTo-Json -Compress
