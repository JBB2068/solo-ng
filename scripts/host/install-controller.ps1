# Install the Solo-NG package on a 3DR Solo controller from this PC.
# Run from the repo root, with only that controller switched on and in Solo mode:
#
#   powershell -ExecutionPolicy Bypass -File scripts\host\install-controller.ps1 -Ssid SoloLink_XXXXXX -Check
#   ... the same without -Check to install, then switch the controller off and on.
#
#   -Check      only look: firmware, card, free space, what is installed. Changes nothing.
#   -Defaults   don't copy the settings in config\local\openipc.conf (the package's defaults)
#   -NoKeys     don't copy the radio keys in config\keys\ (gs.key, drone.key)
#   -Vehicle    solo or camera: for a controller without settings or keys yet (see install.sh)
#   -NoSplash   keep the stock 3DR boot pictures on HDMI (the Solo-NG one is the default;
#               -Splash is still accepted and changes nothing)
#
# Build the package first: python scripts\host\make-package.py. The controller must accept
# this PC's ~\.ssh\artoo_rsa key. Each controller's host key is kept in its own file
# (scripts\host\known_hosts_SSID), because they all use 10.1.1.1.
param([Parameter(Mandatory = $true)][string]$Ssid, [switch]$Check, [switch]$Defaults,
      [switch]$NoKeys, [switch]$Splash, [switch]$NoSplash, [ValidateSet('', 'solo', 'camera')][string]$Vehicle = '')
function Stop-Here($m) { Write-Host "STOP: $m" -ForegroundColor Red; exit 1 }
if ($Ssid -notmatch '^SoloLink_[A-Za-z0-9_-]+$') { Stop-Here "the Wi-Fi name looks wrong: $Ssid" }
$pkg = Get-ChildItem build\out\package\solo-ng-controller-*.tar.gz -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $pkg) { Stop-Here "no package: run python scripts\host\make-package.py" }

function Get-Ssid { ((netsh wlan show interfaces) -match '^\s+SSID\s+:' | Select-Object -First 1) -replace '^\s+SSID\s+:\s*', '' }
for ($i = 0; $i -lt 5 -and (Get-Ssid) -ne $Ssid; $i++) {
    netsh wlan connect name=$Ssid | Out-Null
    Start-Sleep 6
}
if ((Get-Ssid) -ne $Ssid) { Stop-Here "this PC can't join $Ssid (controller on? password saved?)" }

$o = @('-F', 'scripts/host/ssh_config', '-o', "UserKnownHostsFile=scripts/host/known_hosts_$Ssid",
       '-o', 'StrictHostKeyChecking=accept-new', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10')
for ($i = 0; $i -lt 3; $i++) { $v = ssh @o artoo "cat /VERSION"; if ($LASTEXITCODE -eq 0) { break }; Start-Sleep 5 }
if ($LASTEXITCODE -ne 0) { Stop-Here "no SSH access to the controller (is this PC's key on it?)" }
Write-Host "$Ssid runs Open Solo $($v[0]); package $($pkg.Name)"

$d = '/log/solo-ng-install'
ssh @o artoo "rm -rf $d && mkdir -p $d && chmod 700 $d"
if ($LASTEXITCODE -ne 0) { Stop-Here "can't make $d" }
$args2 = @()
$files = @{ 'package.tar.gz' = $pkg.FullName }
if (-not $Defaults -and (Test-Path config\local\openipc.conf)) {
    $files['openipc.conf'] = 'config\local\openipc.conf'; $args2 += "--conf $d/openipc.conf"
}
if (-not $NoKeys) {
    foreach ($k in @(@('gs.key', '--gs-key'), @('drone.key', '--drone-key'))) {
        if (Test-Path "config\keys\$($k[0])") { $files[$k[0]] = "config\keys\$($k[0])"; $args2 += "$($k[1]) $d/$($k[0])" }
    }
}
if ($NoSplash) { $args2 += '--no-splash' }
if ($Vehicle) { $args2 += "--vehicle $Vehicle" }
if ($Check) { $args2 += '--check' }
$ok = $true
foreach ($n in $files.Keys) {
    scp @o -q $files[$n] "artoo:$d/$n"
    if ($LASTEXITCODE -ne 0) { $ok = $false }
}
$rc = 1
if ($ok) {
    ssh @o artoo "cd $d && tar xzf package.tar.gz && sh solo-ng-controller/install.sh $($args2 -join ' ')"
    $rc = $LASTEXITCODE
}
ssh @o artoo "rm -rf $d; sync"        # the keys must not stay there
if ($LASTEXITCODE -ne 0) { Write-Host "note: $d is still on the controller (it holds the radio keys): delete it" -ForegroundColor Yellow }
if (-not $ok) { Stop-Here "copying failed, nothing installed" }
if ($rc -ne 0) { Stop-Here "install.sh stopped, see above" }
