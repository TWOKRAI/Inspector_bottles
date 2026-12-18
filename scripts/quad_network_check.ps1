# Snapshot the quad stand BEFORE cycling the adapter. No settings are changed.
[CmdletBinding()]
param([string]$InterfaceAlias = 'Ethernet')

$ErrorActionPreference = 'Stop'
$nic = Get-NetAdapter -Name $InterfaceAlias
if (@($nic).Count -ne 1) { throw 'Specify a single Ethernet interface.' }
$addresses = Get-NetIPAddress -InterfaceIndex $nic.ifIndex -AddressFamily IPv4
if ('192.168.1.100' -notin $addresses.IPAddress) {
    throw 'Expected quad stand host address 192.168.1.100 on this adapter.'
}
$before = Get-NetAdapterStatistics -Name $nic.Name
$targets = foreach ($ip in '192.168.1.20','192.168.1.5','192.168.1.10','192.168.1.11') {
    $reply = ping.exe -4 -n 1 -w 700 $ip
    $neighbor = Get-NetNeighbor -InterfaceIndex $nic.ifIndex -IPAddress $ip -ErrorAction SilentlyContinue
    [pscustomobject]@{
        ip = $ip
        ping = [bool]($reply -match 'TTL=')
        neighbor = [string]$neighbor.State
    }
}
$after = Get-NetAdapterStatistics -Name $nic.Name
$events = Get-WinEvent -FilterHashtable @{
    LogName = 'System'
    ProviderName = 'Microsoft-Windows-NDIS'
    StartTime = (Get-Date).AddDays(-30)
} -ErrorAction SilentlyContinue | Where-Object {
    $_.Message -like "*$($nic.InterfaceDescription)*"
} | Select-Object -First 10 Id, @{n='time';e={$_.TimeCreated.ToString('s')}}, Message

[pscustomobject]@{
    time = (Get-Date).ToString('s')
    adapter = $nic.InterfaceDescription
    driver = $nic.DriverVersion
    status = $nic.Status
    speed = $nic.LinkSpeed
    rxBytes = $after.ReceivedBytes
    rxDelta = $after.ReceivedBytes - $before.ReceivedBytes
    txDelta = $after.SentBytes - $before.SentBytes
    discarded = $after.ReceivedDiscardedPackets
    errors = $after.ReceivedPacketErrors
    targets = @($targets)
    ndis = @($events)
} | ConvertTo-Json -Depth 4
