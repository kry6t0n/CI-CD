param([Parameter(Mandatory=$true)][string]$ProjectPath)
$ErrorActionPreference='Stop'
$report=@{status='read-only-inspection';productionChanged=$false;ports=@();elevated=$false}
try {
    $project=[IO.Path]::GetFullPath($ProjectPath).TrimEnd('\').ToLowerInvariant()
    $principal=New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    $report.elevated=$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    foreach($port in @(3000,987)) {
        $listeners=@(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
        $owners=@($listeners | Select-Object -ExpandProperty OwningProcess -Unique)
        $row=@{port=$port;listenerCount=$listeners.Count;ownerCount=$owners.Count;matchesExpectedProject=$false}
        if($owners.Count -eq 1) {
            $ownerId=[int]$owners[0]
            $process=Get-CimInstance Win32_Process -Filter "ProcessId=$ownerId"
            $line=([string]$process.CommandLine).ToLowerInvariant()
            $row.processId=$ownerId
            $row.processName=[string]$process.Name
            $row.matchesExpectedProject=$line.Replace('/','\').Contains($project+'\')
            $parent=Get-CimInstance Win32_Process -Filter "ProcessId=$($process.ParentProcessId)"
            $parentLine=([string]$parent.CommandLine).ToLowerInvariant()
            $row.parentIsKnownLauncher=($parent.Name -eq 'node.exe' -and $parentLine.Contains('start-vm-prod-data.js'))
            if($row.parentIsKnownLauncher){$row.launcherProcessId=[int]$parent.ProcessId}
        }
        $report.ports+=,$row
    }
    $report.backendEstablishedConnections=@(Get-NetTCPConnection -State Established -LocalPort 987 -ErrorAction SilentlyContinue).Count
    $report.excelProcessCount=@(Get-Process -Name EXCEL -ErrorAction SilentlyContinue).Count
    $report.schedulerAvailable=[bool](Get-Command Register-ScheduledTask -ErrorAction SilentlyContinue)
} catch {
    $report.status='inspection-incomplete'
    $report.errorType=$_.Exception.GetType().Name
}
$report | ConvertTo-Json -Depth 5 -Compress
