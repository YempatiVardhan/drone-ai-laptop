# hotspot.ps1 - switch on Windows Mobile Hotspot, sharing the drone's FLOW-UFO WiFi
# connection, so the phone can reach the laptop while the laptop is on the drone.
param([string]$Ssid = "FLOW-UFO")

$ErrorActionPreference = "Stop"
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    function Await($op, [Type]$t) {
        $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op))
        $task.Wait(-1) | Out-Null
        $task.Result
    }
    [Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType = WindowsRuntime] | Out-Null
    [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType = WindowsRuntime] | Out-Null

    # the connected FLOW-UFO profile (it has no internet, so look it up by name)
    $profile = [Windows.Networking.Connectivity.NetworkInformation]::GetConnectionProfiles() |
        Where-Object { $_.ProfileName -like "$Ssid*" -and $_.GetNetworkConnectivityLevel() -ne 0 } |
        Select-Object -First 1
    if (-not $profile) { $profile = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile() }
    if (-not $profile) { Write-Host "  HOTSPOT: no WiFi connection to share - is the laptop on $Ssid ?"; exit 1 }

    $tm = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($profile)
    if ($tm.TetheringOperationalState -ne 1) {      # 1 = On
        $r = Await ($tm.StartTetheringAsync()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
        if ($r.Status -ne 0) {
            Write-Host "  HOTSPOT: could not start ($($r.Status)) $($r.AdditionalErrorMessage)"
            Write-Host "  Turn it on by hand: Settings > Network & internet > Mobile hotspot"
            exit 1
        }
    }
    $cfg = $tm.GetCurrentAccessPointConfiguration()
    Write-Host "  HOTSPOT ON   name: $($cfg.Ssid)   password: $($cfg.Passphrase)"
    exit 0
}
catch {
    Write-Host "  HOTSPOT: error - $($_.Exception.Message)"
    Write-Host "  Turn it on by hand: Settings > Network & internet > Mobile hotspot"
    exit 1
}
