<#
.SYNOPSIS
Back up, flash OpenIPC WFB-NG firmware onto, and configure an Eachine Sphere Link (ssc30kq) camera.

.DESCRIPTION
Repeatable host-side workflow for preparing an Eachine Sphere Link air unit for Solo-NG:
  0. prepare   - Download and cache openipc.ssc30kq-nor-wfbng.tgz locally for offline field flashing.
  1. backup    - Verify SoC/flash layout (ssc33x/ssc30kq, mtd0-4) and back up mtd0..mtd4 + /overlay outside the repo.
  2. flash     - Use cached (or download) openipc.ssc30kq-nor-wfbng.tgz, upload kernel+rootfs, run sysupgrade -z -n.
  3. configure - Install PC + controller SSH keys, drone.key, /etc/wfb.yaml, and /etc/majestic.yaml settings.

Always run 'backup' (or 'all') before 'flash'. Never run 'flash' without steady power on the camera.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Step prepare
powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Ip 192.168.1.10 -BackupName sphere-link-1 -Step backup
powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Ip 192.168.1.10 -Step flash -Offline
powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Ip 192.168.1.10 -Step configure
#>
param(
    [string]$Ip = "",

    [ValidateSet("prepare", "backup", "flash", "configure", "all")]
    [string]$Step = "backup",

    [switch]$Offline,

    [string]$BackupName = "",
    [string]$BackupRoot = "$env:USERPROFILE\Documents\OpenIPC-backups",
    [string]$FwUrl = "https://github.com/OpenIPC/builder/releases/download/latest/openipc.ssc30kq-nor-wfbng.tgz",
    [string]$FwCacheDir = "build\out\camera-fw",
    [int]$Channel = 161,
    [int]$TxPower = 20,
    [int]$Mcs = 1,
    [int]$Bitrate = 3000,
    [int]$Fps = 60,
    [ValidateSet("mavfwd", "msposd")]
    [string]$TelemetryRouter = "mavfwd"
)

$ErrorActionPreference = "Stop"
$SshKey = "$env:USERPROFILE\.ssh\artoo_rsa"
$SshOpts = @("-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10")
if (Test-Path $SshKey) {
    $SshOpts = @("-i", $SshKey) + $SshOpts
}

function Invoke-CamSsh {
    param([string]$Cmd)
    & ssh @SshOpts "root@$Ip" $Cmd
    if ($LASTEXITCODE -ne 0) {
        throw "SSH command failed (exit $LASTEXITCODE): $Cmd"
    }
}

function Do-Backup {
    if (-not $BackupName) {
        $BackupName = "sphere-link-" + (Get-Date -Format "yyyyMMdd-HHmmss")
    }
    $dest = Join-Path $BackupRoot $BackupName
    New-Item -ItemType Directory -Force -Path $dest | Out-Null

    Write-Host "Checking camera hardware and flash layout at $Ip..."
    $info = & ssh @SshOpts "root@$Ip" "ipcinfo --chip 2>/dev/null; cat /proc/mtd; lsusb 2>/dev/null"
    if ($LASTEXITCODE -ne 0) { throw "Cannot reach root@$Ip over SSH." }
    $info | ForEach-Object { Write-Host "  $_" }
    if (($info -join "`n") -notmatch "ssc30kq|ssc33x") {
        throw "Expected ssc30kq/ssc33x SoC; aborting to avoid flashing the wrong hardware."
    }
    if (($info -join "`n") -notmatch "mtd4:") {
        throw "Expected 5 MTD partitions (mtd0..mtd4); aborting."
    }

    $info | Set-Content -Encoding utf8 (Join-Path $dest "device-info.txt")

    foreach ($m in 0..4) {
        $outFile = Join-Path $dest "mtd$m.bin"
        Write-Host "Backing up /dev/mtd$m -> $outFile ..."
        & cmd /c "ssh $($SshOpts -join ' ') root@$Ip `"cat /dev/mtd$m`" > `"$outFile`""
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $outFile) -or (Get-Item $outFile).Length -eq 0) {
            throw "Failed backing up /dev/mtd$m"
        }
    }

    $ovFile = Join-Path $dest "overlay.tar.gz"
    Write-Host "Backing up /overlay -> $ovFile ..."
    & cmd /c "ssh $($SshOpts -join ' ') root@$Ip `"tar -czf - /overlay 2>/dev/null`" > `"$ovFile`""

    $remoteMd5 = & ssh @SshOpts "root@$Ip" "md5sum /dev/mtd0 /dev/mtd1 /dev/mtd2 /dev/mtd3 /dev/mtd4"
    $localMd5 = 0..4 | ForEach-Object {
        $h = (Get-FileHash (Join-Path $dest "mtd$_.bin") -Algorithm MD5).Hash.ToLower()
        "$h  /dev/mtd$_"
    }
    "=== remote ===" | Set-Content (Join-Path $dest "md5sums.txt")
    $remoteMd5 | Add-Content (Join-Path $dest "md5sums.txt")
    "=== local ===" | Add-Content (Join-Path $dest "md5sums.txt")
    $localMd5 | Add-Content (Join-Path $dest "md5sums.txt")

    for ($i = 0; $i -le 4; $i++) {
        $rHash = ($remoteMd5[$i] -split '\s+')[0].ToLower()
        $lHash = ($localMd5[$i] -split '\s+')[0].ToLower()
        if ($rHash -ne $lHash) {
            throw "MD5 mismatch on mtd${i}: remote=$rHash local=$lHash"
        }
    }
    Write-Host "Backup complete and MD5-verified in $dest"
}

function Do-Prepare {
    New-Item -ItemType Directory -Force -Path $FwCacheDir | Out-Null
    $tgz = Join-Path $FwCacheDir "openipc.ssc30kq-nor-wfbng.tgz"
    if (-not (Test-Path $tgz)) {
        if ($Offline) {
            throw "Offline mode requested, but cached firmware is missing: $tgz`nRun with -Step prepare while online first."
        }
        Write-Host "Downloading $FwUrl -> $tgz ..."
        Invoke-WebRequest -Uri $FwUrl -OutFile $tgz
    } else {
        Write-Host "Using cached firmware archive: $tgz"
    }

    $extractDir = Join-Path $FwCacheDir "extracted"
    if (Test-Path $extractDir) { Remove-Item $extractDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $extractDir | Out-Null
    & tar -xzf $tgz -C $extractDir
    if ($LASTEXITCODE -ne 0) { throw "tar extract failed" }

    $kernel = Join-Path $extractDir "uImage.ssc30kq"
    $rootfs = Join-Path $extractDir "rootfs.squashfs.ssc30kq"
    if (-not (Test-Path $kernel) -or -not (Test-Path $rootfs)) {
        throw "Expected uImage.ssc30kq and rootfs.squashfs.ssc30kq inside $tgz"
    }
    $hash = (Get-FileHash $tgz -Algorithm SHA256).Hash.ToLower()
    Write-Host "Firmware ready for offline flashing (sha256: $hash)"
    return @($kernel, $rootfs)
}

function Do-Flash {
    $ans = Read-Host "Confirm the camera at $Ip is on STEADY POWER and backed up. Type FLASH to continue"
    if ($ans -ne "FLASH") {
        Write-Host "Aborted."
        exit 1
    }

    $parts = Do-Prepare
    $kernel = $parts[0]
    $rootfs = $parts[1]

    Write-Host "Uploading kernel and rootfs to /tmp/fw/ on $Ip..."
    Invoke-CamSsh "rm -rf /tmp/fw && mkdir -p /tmp/fw"
    & scp @SshOpts $kernel $rootfs "root@${Ip}:/tmp/fw/"
    if ($LASTEXITCODE -ne 0) { throw "scp failed" }

    Write-Host "Starting sysupgrade -z -n (camera will reboot in ~60-90 s)..."
    Invoke-CamSsh "cd /tmp/fw && nohup sysupgrade -z -n --kernel=/tmp/fw/uImage.ssc30kq --rootfs=/tmp/fw/rootfs.squashfs.ssc30kq > /tmp/su.log 2>&1 < /dev/null & sleep 5; cat /tmp/su.log"

    Write-Host "Waiting for $Ip to reboot..."
    Start-Sleep -Seconds 45
    $up = $false
    for ($i = 0; $i -lt 30; $i++) {
        if (Test-Connection -ComputerName $Ip -Count 1 -Quiet) {
            $up = $true
            break
        }
        Start-Sleep -Seconds 3
    }
    if (-not $up) {
        Write-Warning "$Ip did not answer ping yet. Check router DHCP or serial console."
        return
    }
    Write-Host "Camera is back online at $Ip."
    Write-Host "IMPORTANT: New OpenIPC firmware forces a root password change on first SSH login."
    Write-Host "Run: ssh root@$Ip   (default password 12345 -> set your password), then run -Step configure."
}

function Do-Configure {
    $droneKey = "config\keys\drone.key"
    if (-not (Test-Path $droneKey)) {
        throw "Missing $droneKey. Copy or generate your WFB-NG drone.key first."
    }

    if (Test-Path "$env:USERPROFILE\.ssh\artoo_rsa.pub") {
        Write-Host "Installing PC SSH key..."
        powershell -ExecutionPolicy Bypass -File scripts\host\add-camera-key.ps1 $Ip
    }
    if (Test-Path "config\keys\controller-camera.pub") {
        Write-Host "Installing controller HDMI-menu SSH key..."
        powershell -ExecutionPolicy Bypass -File scripts\host\add-controller-key-to-camera.ps1 $Ip
    }

    Write-Host "Backing up existing /etc configs (.bak) and uploading drone.key..."
    Invoke-CamSsh "for f in /etc/drone.key /etc/wfb.yaml /etc/majestic.yaml /etc/rc.local; do [ -f `$f ] && [ ! -f `${f}.bak ] && cp -p `$f `${f}.bak; done"
    & scp @SshOpts $droneKey "root@${Ip}:/etc/drone.key"
    if ($LASTEXITCODE -ne 0) { throw "scp drone.key failed" }

    $localKeyMd5 = (Get-FileHash $droneKey -Algorithm MD5).Hash.ToLower()
    $remoteKeyMd5 = ((& ssh @SshOpts "root@$Ip" "md5sum /etc/drone.key") -split '\s+')[0].ToLower()
    if ($localKeyMd5 -ne $remoteKeyMd5) {
        throw "drone.key MD5 mismatch: local=$localKeyMd5 remote=$remoteKeyMd5"
    }

    Write-Host "Applying /etc/wfb.yaml and /etc/majestic.yaml settings..."
    $cfgScript = @"
yaml-cli -i /etc/wfb.yaml -s .wireless.channel $Channel
yaml-cli -i /etc/wfb.yaml -s .wireless.width 20
yaml-cli -i /etc/wfb.yaml -s .wireless.txpower $TxPower
yaml-cli -i /etc/wfb.yaml -s .wireless.link_control none
yaml-cli -i /etc/wfb.yaml -s .wireless.mlink 1500
yaml-cli -i /etc/wfb.yaml -s .broadcast.mcs_index $Mcs
yaml-cli -i /etc/wfb.yaml -s .broadcast.stbc 0
yaml-cli -i /etc/wfb.yaml -s .broadcast.ldpc 0
yaml-cli -i /etc/wfb.yaml -s .broadcast.link_id 7669206
yaml-cli -i /etc/wfb.yaml -s .telemetry.router $TelemetryRouter
yaml-cli -i /etc/wfb.yaml -s .telemetry.serial ttyS2
if grep -q alink_drone /etc/rc.local 2>/dev/null; then
    sed -i '/alink_drone/d' /etc/rc.local
fi
cli -s .video0.codec h264
cli -s .video0.size 1280x720
cli -s .video0.fps $Fps
cli -s .video0.bitrate $Bitrate
cli -s .video0.rcMode cbr
cli -s .video0.gopSize 1
killall -1 majestic 2>/dev/null || true
cat /etc/wfb.yaml
"@ -replace "`r", ""

    $cfgScript | & ssh @SshOpts "root@$Ip" "tr -d '\r' | sh -s"
    if ($LASTEXITCODE -ne 0) { throw "Remote configuration failed" }

    Write-Host "Configuration applied. Rebooting camera to start WFB-NG with the new settings..."
    Invoke-CamSsh "reboot"
}

if ($Step -ne "prepare" -and -not $Ip) {
    throw "-Ip is required for -Step $Step"
}

switch ($Step) {
    "prepare"   { Do-Prepare | Out-Null }
    "backup"    { Do-Backup }
    "flash"     { Do-Flash }
    "configure" { Do-Configure }
    "all"       { Do-Backup; Do-Flash; Write-Host "After setting the root password on first login, run -Step configure." }
}
