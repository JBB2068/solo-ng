# Set up a 3DR Solo controller from start to finish, from this PC, for either use:
#   - with a Solo: the Solo is found on the controller's Wi-Fi and set up too
#   - only a controller, for an OpenIPC camera (needs the 5 GHz Wi-Fi card)
#
#   powershell -ExecutionPolicy Bypass -File scripts\host\setup-controller.ps1 -Ssid SoloLink_XXXXXX
#
# What it does, skipping whatever is already done:
#   1. joins the Wi-Fi and adds this PC's SSH key (asks for each device's root password)
#   2. looks for a Solo. If none answers it asks once: Solo or camera?
#   3. Open Solo 4.0.0 where something older runs. With an older Solo, Solo Web Utility's
#      Full Install does it, for Solo, Cube and controller: this starts its installer, opens
#      its page and waits. A controller alone is updated from here. Erases settings; asks first.
#   4. installs the Solo-NG package on the controller, and its other half on the Solo
#
#   -Check                 only look; changes nothing except adding the SSH keys
#   -Vehicle solo|camera   don't look or ask
#   -Utility FILE          Solo Web Utility's Windows installer (default: the newest one in
#                          build\out\firmware, Documents\SoloWebUtility2\release\dist, Downloads)
#   -Yes                   don't ask before the Open Solo update
#   -Defaults -NoKeys -Splash      as in install-controller.ps1
#
# Only these two devices may be on, batteries well charged, props OFF. The controller's image
# comes from build\out\firmware\ (get-opensolo.py), packages from build\out\package\ (make-package.py).
param([Parameter(Mandatory = $true)][string]$Ssid, [switch]$Check, [switch]$Yes,
      [ValidateSet('auto', 'solo', 'camera')][string]$Vehicle = 'auto',
      [string]$Utility = '',
      [switch]$Defaults, [switch]$NoKeys, [switch]$Splash)
Set-Location (Join-Path $PSScriptRoot '..\..')
function Stop-Here($m) { Write-Host "STOP: $m" -ForegroundColor Red; exit 1 }
if ($Ssid -notmatch '^SoloLink_[A-Za-z0-9_-]+$') { Stop-Here "the Wi-Fi name looks wrong: $Ssid" }
$wait = 10; if ($env:SOLO_NG_TEST_WAIT) { $wait = [double]$env:SOLO_NG_TEST_WAIT }      # test-setup-controller.py
$fw = 'build\out\firmware'
$image = "$fw\3dr-controller.tar.gz"; $md5 = '5dc6ebaca3776cd4d23d5384861ac0ae'
$dev = @{
    controller = @{ Host = 'artoo'; Known = "scripts/host/known_hosts_$Ssid" }
    solo       = @{ Host = 'solo'; Known = "scripts/host/known_hosts_${Ssid}_solo" }
}
$pairing = 'Pair them: hold the Pair button under the Solo for 5 s, then A + B on the controller for 3 s.'

function Wait-Step([double]$n) { Start-Sleep -Milliseconds ([int]($wait * 1000 * $n)) }
function Get-Ssid { ((netsh wlan show interfaces) -match '^\s+SSID\s+:' | Select-Object -First 1) -replace '^\s+SSID\s+:\s*', '' }
function Join-Wifi([int]$tries) {
    for ($i = 0; $i -lt $tries; $i++) {
        if ((Get-Ssid) -eq $Ssid) { return $true }
        netsh wlan connect name=$Ssid | Out-Null
        Wait-Step 1
    }
    return (Get-Ssid) -eq $Ssid
}
function Get-SshArgs($d) {
    return @('-F', 'scripts/host/ssh_config', '-o', "UserKnownHostsFile=$($dev[$d].Known)",
             '-o', 'StrictHostKeyChecking=accept-new', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8')
}
function Invoke-On($d, $cmd) { $o = Get-SshArgs $d; ssh @o $dev[$d].Host $cmd }
function Test-Answers($d) {      # its SSH server answers, with or without our key
    $t = (Invoke-On $d 'true' 2>&1 | Out-String)
    return ($LASTEXITCODE -eq 0 -or $t -match 'Permission denied')
}
function Get-Version($d) {       # first line of /VERSION, '' without a login
    $v = @(Invoke-On $d 'cat /VERSION' 2>$null)
    if ($LASTEXITCODE -eq 0 -and $v.Count) { return "$($v[0])".Trim() }
    return ''
}
function Connect-Device($d) {    # its version, after adding the key if needed
    $v = Get-Version $d
    if (-not $v) {
        & "$PSScriptRoot\add-controller-key.ps1" -Ssid $Ssid -Device $d | Out-Host
        if ($LASTEXITCODE -ne 0) { Stop-Here "no login on the $d" }
        $v = Get-Version $d
    }
    if (-not $v) { Stop-Here "no answer from the $d" }
    return $v
}
function Wait-Device($d, [int]$steps) {
    for ($i = 0; $i -lt $steps; $i++) {
        if ((Join-Wifi 1) -and (Test-Answers $d)) { return $true }
        Wait-Step 1
    }
    return $false
}
function Reset-HostKey($d) {     # after a clean install the device has a new one
    $k = $dev[$d].Known
    if (Test-Path $k) { Move-Item -Force $k "$k.before-opensolo4" }
}
function Find-Utility {
    if ($Utility) { return (Get-Item $Utility -ErrorAction SilentlyContinue) }
    $dirs = $fw, "$env:USERPROFILE\Documents\SoloWebUtility2\release\dist", "$env:USERPROFILE\Downloads"
    return (Get-ChildItem $dirs -Filter 'Solo Web Utility*Installer*.exe' -ErrorAction SilentlyContinue |
        Where-Object { $_.VersionInfo.FileVersion } |
        Sort-Object { [version]($_.VersionInfo.FileVersion -replace '[^0-9.]', '') }, LastWriteTime | Select-Object -Last 1)
}
function Get-Cube {              # what the Cube says: Armed '0', '1' or '?'; Color 'black', 'green' or ''
    # A green Cube never runs 3DR's own firmware (1.x): with that it is the black one. Newer
    # ArduCopter names its board (cube-info.py); version 3.5 doesn't, and can be either.
    $o = Get-SshArgs solo
    scp @o -q scripts/target/cube-info.py solo:/tmp/cube-info.py 2>$null
    $t = (Invoke-On solo 'echo VER=$(sed -n 1p /PIX_VERSION); python /tmp/cube-info.py; rm -f /tmp/cube-info.py' 2>$null | Out-String)
    $v = if ($t -match '(?m)^VER=\D*(\d+\.\d+(\.\d+)?)') { $Matches[1] } else { 'unknown' }
    $armed = if ($t -match '(?m)^ARMED=([01])') { $Matches[1] } else { '?' }
    $color = if ($t -match '(?m)^BOARD=(black|green)') { $Matches[1] } elseif ($v -match '^1\.') { 'black' } else { '' }
    Write-Host "Cube: $(if ($color) { $color } else { 'black or green, can''t tell' }) (firmware $v)"
    return @{ Armed = $armed; Color = $color }
}
function Update-Pair {           # Solo, Cube and controller, by Solo Web Utility's Full Install
    Write-Host "1. Solo Web Utility's installer opens now. Install it on the Solo, then close it." -ForegroundColor Yellow
    Start-Process $exe.FullName -Wait
    Write-Host '2. Its page opens: http://10.1.1.10/ . Sign in, open the Firmware Update tab, choose the' -ForegroundColor Yellow
    Write-Host "   $($cube.ToUpper()) Cube and start the Full Install." -ForegroundColor Yellow
    Write-Host '   LEAVE EVERYTHING ON. This window goes on by itself when both are back (it waits an hour).'
    if (-not $env:SOLO_NG_TEST_WAIT) { Start-Process 'http://10.1.1.10/' }
    # Done when both answer with a new host key: that is what a clean install leaves.
    $left = @('controller', 'solo'); $told = $false
    for ($i = 0; $i -lt 360 -and $left.Count; $i++) {
        if (Join-Wifi 1) {
            foreach ($d in @($left)) {
                $t = (Invoke-On $d 'true' 2>&1 | Out-String)
                if ($t -match 'Host key verification failed|IDENTIFICATION HAS CHANGED') {
                    Write-Host "The $d is back."
                    Reset-HostKey $d
                    $left = @($left | Where-Object { $_ -ne $d })
                }
            }
            if ($left.Count -eq 1 -and $left[0] -eq 'solo' -and -not $told) { Write-Host $pairing -ForegroundColor Yellow; $told = $true }
        }
        if ($left.Count) { Wait-Step 1 }
    }
    if ($left.Count) { Stop-Here "no finished Full Install seen on: $($left -join ', '). Look at the utility's page; run this again when it is done." }
}
function Update-Controller {     # the same flags as Solo Web Utility sets on a controller
    $o = Get-SshArgs controller
    scp @o -q package/controller/update-opensolo.sh artoo:/tmp/update-opensolo.sh
    if ($LASTEXITCODE -ne 0) { Stop-Here 'copying to the controller failed, nothing changed' }
    Invoke-On controller 'sh /tmp/update-opensolo.sh prepare' | Out-Host
    if ($LASTEXITCODE -ne 0) { Stop-Here 'the controller is not ready for the update, see above' }
    Write-Host 'Copying Open Solo 4 to the controller (75 MB, a few minutes)...'
    scp @o -q $image artoo:/log/updates/3dr-controller.tar.gz
    if ($LASTEXITCODE -ne 0) { Stop-Here 'copying the image failed; the controller still runs its old system' }
    $r = @(Invoke-On controller 'sh /tmp/update-opensolo.sh start')
    $r | Out-Host
    if (-not ($r -contains 'UPDATE STARTED')) { Stop-Here 'the update did not start; the controller still runs its old system' }
    Reset-HostKey controller
    Write-Host 'Updating. LEAVE EVERYTHING ON; it restarts by itself, about 6 minutes...' -ForegroundColor Yellow
    Wait-Step 6
    if (-not (Wait-Device controller 90)) { Stop-Here "the controller is not back after 15 minutes. Leave it on and look at its screen; run this again once $Ssid is back." }
    Write-Host 'The controller is back.'
}
# ------------------------------------------------------------------ 1. connect
if (-not (Join-Wifi 5)) { Stop-Here "this PC can't join $Ssid (controller on? password saved in Windows?)" }
$cv = Connect-Device controller
Write-Host "Controller: version $cv"

# ------------------------------------------------------------------ 2. Solo or camera?
$flies = $Vehicle
if ($flies -eq 'auto') {
    $flies = if (Wait-Device solo 3) { 'solo' } else { '' }
    while (-not $flies) {
        if ($Check) { Write-Host 'Solo: none answers. With -Check nothing is asked.'; break }
        Write-Host ''
        Write-Host 'No Solo answers on this controller. What will it fly?' -ForegroundColor Yellow
        Write-Host '  S  a Solo: switch it on now (props off), wait until the controller shows it, then type S'
        Write-Host '  C  an OpenIPC camera, no Solo'
        $a = "$(Read-Host 'S or C (anything else stops)')".Trim().ToUpper()
        if ($a -eq 'C') { $flies = 'camera' }
        elseif ($a -eq 'S') {
            if (Wait-Device solo 6) { $flies = 'solo' } else { Write-Host "Still no answer. $pairing" }
        } else { Stop-Here 'nothing changed' }
    }
}
$sv = ''
if ($flies -eq 'solo') {
    if (-not (Wait-Device solo 3)) { Stop-Here "the Solo doesn't answer. $pairing" }
    $sv = Connect-Device solo
    Write-Host "Solo: version $sv"
    $info = Get-Cube
    if ($info.Armed -eq '1') { Stop-Here 'the Solo is ARMED. Nothing changed.' }
    $cube = $info.Color
} elseif ($flies) { Write-Host 'Vehicle: OpenIPC camera, no Solo' }

# ------------------------------------------------------------------ 3. Open Solo 4
$old = @(); if ($sv -and $sv -ne '4.0.0') { $old += 'solo' }; if ($cv -ne '4.0.0') { $old += 'controller' }
if ($old.Count) {
    $pair = $old -contains 'solo'
    if ($pair) {
        $exe = Find-Utility
        if (-not $exe) { Stop-Here 'the Solo needs Open Solo 4.0.0, and Solo Web Utility''s installer was not found (-Utility FILE)' }
        Write-Host "Update with: $($exe.Name)"
    } else {
        if (-not (Test-Path $image)) { Stop-Here "the controller needs Open Solo 4.0.0, and $image is missing (get-opensolo.py)" }
        if ((Get-FileHash $image -Algorithm MD5).Hash.ToLower() -ne $md5) { Stop-Here "$image is damaged" }
    }
    if ($Check) { Write-Host "Open Solo 4.0.0 would be installed first on: $($old -join ', '). Nothing changed."; exit 0 }
    if ($pair -and -not $cube) {
        Write-Host 'Look at the flight controller inside the Solo: the original Cube is black, the replacement is green.' -ForegroundColor Yellow
        Write-Host 'The wrong firmware must not go on it.'
        $a = "$(Read-Host 'B (black) or G (green), anything else stops')".Trim().ToUpper()
        if ($a -eq 'B') { $cube = 'black' } elseif ($a -eq 'G') { $cube = 'green' } else { Stop-Here 'nothing changed' }
    }
    if (-not $Yes) {
        Write-Host ''
        Write-Host "Open Solo 4.0.0 goes on first$(if ($pair) { ', on the Solo and the controller' } else { ', on the controller' }). About 10 minutes." -ForegroundColor Yellow
        Write-Host '  - It erases the settings and pairing. The Wi-Fi password goes back to the standard one.'
        Write-Host '  - Don''t switch anything off; batteries at least half full.'
        if ($pair) {
            Write-Host '  - PROPS OFF. The Solo''s flight controller gets new firmware too: check its settings'
            Write-Host '    and calibrate (level, compass) before you fly.'
        }
        if ((Read-Host 'Type UPDATE to go on, anything else to stop') -cne 'UPDATE') { Stop-Here 'nothing changed' }
    }
    if ($pair) { Update-Pair } else { Update-Controller }

    Write-Host 'The update erased this PC''s key, so once more:'
    $cv = Connect-Device controller
    if ($cv -ne '4.0.0') { Stop-Here "the controller still runs ${cv}: the update did not take" }
    # The first start also writes the controller's screen firmware. Restarting during
    # that could ruin it, so wait until it reports the new version.
    for ($i = 0; $i -lt 60; $i++) {
        $s = (Invoke-On controller 'cat /STM_VERSION' 2>$null | Out-String)
        if ($s -match '4\.0\.0') { break }
        if ($i -eq 0) { Write-Host 'Waiting for the screen firmware...' }
        Wait-Step 1
    }
    if ($s -notmatch '4\.0\.0') { Stop-Here 'the screen firmware is not up to date yet. Leave the controller on, look at its screen, then run this again.' }
    Write-Host 'Controller: Open Solo 4.0.0 is installed.' -ForegroundColor Green

    if ($sv) {
        if (-not $pair) { Write-Host $pairing -ForegroundColor Yellow }
        if (-not (Wait-Device solo 120)) { Stop-Here "the Solo did not come back. $pairing Then run this again: it goes on from here." }
        $sv = Connect-Device solo
        if ($sv -ne '4.0.0') { Stop-Here "the Solo still runs ${sv}: the update did not take" }
        Write-Host 'Solo: Open Solo 4.0.0 is installed.' -ForegroundColor Green
    }
}
if ($flies -eq 'solo' -and -not $Check) {
    # On a Solo that came from 3DR's own software, Solo Web Utility updates the Cube after
    # the first start on Open Solo, with one more restart. Nothing may get in its way.
    $q = '[ -e /log/firmware/pending_cube/pending.json ] && echo WAITING || echo CLEAR'; $t = ''
    for ($i = 0; $i -lt 120; $i++) {
        $t = (Invoke-On solo $q 2>$null | Out-String)
        if ($t -match 'CLEAR') { break }
        if ($i -eq 0) { Write-Host 'The Cube is still to be updated: leave the Solo on, its lights change colours for a few minutes...' -ForegroundColor Yellow }
        Wait-Step 1
    }
    if ($t -notmatch 'CLEAR') { Stop-Here 'the Cube update has not finished. Look at the Firmware Update tab on http://10.1.1.10/ , then run this again.' }
}
# ------------------------------------------------------------------ 4. the packages
$a = @{ Ssid = $Ssid }
foreach ($n in 'Check', 'Defaults', 'NoKeys', 'Splash') { if ((Get-Variable $n).Value) { $a[$n] = $true } }
if ($flies) { $a['Vehicle'] = $flies }
& "$PSScriptRoot\install-controller.ps1" @a
if ($LASTEXITCODE -ne 0) { exit 1 }
if ($flies -eq 'camera') {
    if (-not "$(Invoke-On controller "iw phy phy0 info | grep 'MHz \[161\]'")") {
        Write-Host 'NOTE: this controller has the stock 2.4 GHz Wi-Fi card. The OpenIPC camera needs the 5 GHz card (WLE200NX); after fitting it, the controller sets itself up for it.' -ForegroundColor Yellow
    }
}
if ($flies -ne 'solo' -or $Check) { exit 0 }

$pkg = Get-ChildItem build\out\package\solo-ng-solo-*.tar.gz -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $pkg) { Stop-Here 'no package for the Solo: run python scripts\host\make-package.py' }
# The Solo has to use the controller's channel, link id, FEC and key.
$conf = @(Invoke-On controller "grep -E '^(CHANNEL|BANDWIDTH|LINK_ID|FEC_START)=' /opt/solo-openipc/etc/openipc.conf")
$set = ''
foreach ($l in $conf) {
    if ($l -match '^(CHANNEL|BANDWIDTH|LINK_ID)=([A-Za-z0-9]+)') { $set += " --set $($Matches[1])=$($Matches[2])" }
    if ($l -match '^FEC_START=(\d+)/(\d+)') { $set += " --set VIDEO_FEC_K=$($Matches[1]) --set VIDEO_FEC_N=$($Matches[2])" }
}
if (([regex]::Matches($set, '--set')).Count -ne 5) { Stop-Here "can't read the controller's link settings; the Solo's half is not installed" }
$tmp = Join-Path $env:TEMP ("solo-ng-" + [guid]::NewGuid().ToString('N'))
$oc = Get-SshArgs controller; $os = Get-SshArgs solo
$d = '/log/solo-ng-install'; $rc = 1
try {
    scp @oc -q 'artoo:/opt/solo-openipc/keys/drone.key' $tmp
    if ($LASTEXITCODE -ne 0) { Stop-Here 'no drone.key on the controller; the Solo''s half is not installed' }
    Invoke-On solo "rm -rf $d && mkdir -p $d && chmod 700 $d"
    scp @os -q $pkg.FullName "solo:$d/package.tar.gz"
    if ($LASTEXITCODE -eq 0) { scp @os -q $tmp "solo:$d/drone.key" }
    if ($LASTEXITCODE -eq 0) {
        Invoke-On solo "cd $d && tar xzf package.tar.gz && sh solo-ng-solo/install.sh --drone-key $d/drone.key$set"
        $rc = $LASTEXITCODE
    }
} finally {
    Remove-Item -Force $tmp -ErrorAction SilentlyContinue
    Invoke-On solo "rm -rf $d; sync"        # the key must not stay there
}
if ($rc -ne 0) { Stop-Here 'the Solo''s half is not installed, see above. Run this again.' }
Write-Host 'Done. Switch the Solo and the controller off and on to use it.' -ForegroundColor Green
exit 0
