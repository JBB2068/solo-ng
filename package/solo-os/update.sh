#!/bin/sh
# Puts Open Solo 4.0.0 with Solo Web Utility on a Solo that has 3DR's own software.
# The controller copies it to the Solo, next to the files below, and starts it (bin/drone_pkg.py).
#
#   sh update.sh JOB CUBE      CUBE: CubeSolo (the stock one) or CubeGreen
#
#   3dr-solo.tar.gz + .md5     the system image, as Solo Web Utility's Full Install uses it
#   arducopter_CUBE_*.apj      firmware for the Cube
#
# The work is done by the updater built into 3DR's kernel, the way 3DR's app used it: one package
# and the flag UPDATE in /log/updates, then a restart. It checks the md5, writes the system
# partition (mmcblk0p2) and restarts. The factory system (mmcblk0p1) is never touched, so 3DR's
# factory reset still works. The Cube's firmware is parked the way the Utility does it
# (flash_mgr.py, PENDING_CUBE_DIR): on its first start there the Utility loads it.
#
# Settings start fresh, as with Full Install, except the pairing, so the Solo comes back to this
# controller by itself (its start-up check /etc/init.d/configinit carries that file over).
# Until the last step nothing on the Solo is changed outside /log.
#
# R (SOLO_OS_ROOT) and SOLO_OS_REBOOT are only for scripts/host/test-solo-os.py.

R=${SOLO_OS_ROOT:-}
JOB=${1:-manual}; CUBE=$2
HERE=$(cd "$(dirname "$0")" && pwd)
STATUS=$R/log/solo-drone-install.status
UPD=$R/log/updates; FW=$R/log/firmware; RW=$R/mnt/rootfs.rw
IMG=3dr-solo.tar.gz
KEEP="wpa_supplicant.conf wpa_supplicant.conf.md5 wpa_supplicant.base wpa_supplicant.base.md5 wpa_supplicant.orig.md5"

say() { echo "$(date +%H:%M:%S) $1: $2"; echo "$JOB $1 $2" > $STATUS.new && mv $STATUS.new $STATUS; }
die() { say "failed" "$*"; exit 1; }
on() { grep -q "^$1 $R$2 " $R/proc/mounts; }

say "run" "checking"
[ "$(id -u)" = 0 ] || die "run it as root"
sed -n 2p $R/VERSION | grep -q '^3dr-solo-' || die "this is not a Solo"
OSV=$(sed -n 1p $R/VERSION)
! echo "$OSV" | awk -F. '{ exit !($1 ~ /^[0-9]+$/ && $1 >= 4) }' || die "this Solo has Open Solo $OSV already"
on /dev/mmcblk0p3 /mnt/rootfs.rw && on /dev/mmcblk0p4 /log || die "its storage is not laid out as on a 3DR Solo"
P2=$(awk '$4 == "mmcblk0p2" { print $3 }' $R/proc/partitions)
[ "${P2:-0}" -ge 90000 ] || die "its system partition is too small ($P2 KB)"
for p in $R/proc/[0-9]*; do
    tr '\0' ' ' < $p/cmdline 2>/dev/null | grep -q -E '^[^ ]*python[0-9.]* [^ ]*(pixhawk|uploader|px_uploader|gimbal_update)\.py|^[^ ]*sh [^ ]*sololink_config .*--(update|reset)' && \
        die "an update is running on it. Wait until it has finished"
done
set -- "$HERE"/arducopter_${CUBE}_*.apj
[ -n "$CUBE" ] && [ $# = 1 ] && [ -s "$1" ] || die "no firmware for the Cube ($CUBE)"
APJ=$1
(cd "$HERE" && md5sum -c MANIFEST.md5 >/dev/null 2>&1) || die "the copy is damaged. Try again"
MD5=$(md5sum < "$HERE/$IMG" | cut -d' ' -f1)
NAMES=$(tar tzf "$HERE/$IMG" | sed 's|^\./||' | grep -v '^$' | sort | tr '\n' ' ')
[ "$NAMES" = "3dr-solo-imx6solo-3dr-1080p.squashfs imx6solo-3dr-1080p.dtb u-boot.imx uImage " ] || die "the image is not one for a Solo ($NAMES)"

say "run" "preparing"
rm -rf $FW/pending_cube.new; mkdir -p $FW/pending_cube.new || die "can't write to /log"
cp "$APJ" $FW/ && cp "$APJ" $FW/pending_cube.new/arducopter.apj || die "can't write to /log"
A=$(md5sum < "$APJ" | cut -d' ' -f1)
[ "$(md5sum < $FW/pending_cube.new/arducopter.apj | cut -d' ' -f1)" = "$A" ] || die "copying the Cube's firmware failed"
printf '{"cube_type": "%s", "firmware": "%s", "md5": "%s", "created": "%s", "tries": 0, "stage": "parked"}\n' \
    "$CUBE" "${APJ##*/}" "$A" "$(date '+%Y-%m-%d %H:%M:%S')" > $FW/pending_cube.new/pending.json
rm -rf $FW/pending_cube && mv $FW/pending_cube.new $FW/pending_cube || die "can't write to /log"
# exactly one package: the updater takes the last one it finds
rm -rf $UPD && mkdir -p $UPD && mv "$HERE/$IMG" $UPD/$IMG || die "can't write to /log"
echo "$MD5  $IMG" > $UPD/$IMG.md5
sync
[ "$(md5sum < $UPD/$IMG | cut -d' ' -f1)" = "$MD5" ] && [ "$(ls $UPD | wc -l)" -eq 2 ] || { rm -rf $UPD; die "the package did not stay whole"; }

say "ok" "ready, restarting"
sleep 5                     # for the controller to read that
touch $UPD/UPDATE; sync
# Fresh settings: the writable layer is emptied, except the pairing.
cd $RW || exit 1
for f in * .[!.]* ..?*; do
    [ -e "$f" ] || [ -L "$f" ] || continue
    [ "$f" = lost+found ] || [ "$f" = etc ] || rm -rf "$f"
done
if cd $RW/etc; then
    for f in * .[!.]* ..?*; do
        [ -e "$f" ] || [ -L "$f" ] || continue
        case " $KEEP " in *" $f "*) ;; *) rm -rf "$f" ;; esac
    done
fi
cd /; sync
if [ -n "$SOLO_OS_REBOOT" ]; then sh -c "$SOLO_OS_REBOOT"; else reboot; fi