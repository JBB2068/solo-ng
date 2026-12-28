#!/bin/sh
# Solo-NG install package for a 3DR Solo controller on Open Solo 4.0.0.
# Run as root on the controller, from the unpacked package folder:
#
#   sh install.sh --check              only the checks below, change nothing
#   sh install.sh                      install or update
#     --conf FILE        take the settings from another controller's openipc.conf
#     --gs-key FILE      radio key of the controller (gs.key); not part of the package
#     --drone-key FILE   the matching drone.key (for the air unit; the page offers it as a download)
#     --vehicle solo|camera|ask   what it will fly. Only fills in what is not there yet:
#                        new settings: solo = Stock SoloLink at power-on, camera = start in
#                        OpenIPC camera mode, ask = the controller screen asks at power-on
#                        (A = Solo, B = OpenIPC camera); no radio key yet: OpenIPC's public
#                        default key (what cameras come with)
#     --set-vehicle      with --vehicle: set it also when there are settings already (the
#                        owner chose it in the setup program just now)
#     --no-splash        keep the stock 3DR boot pictures on HDMI. By default the Solo-NG
#                        picture replaces them (install-boot-splash.sh; uninstall.sh undoes it)
#     --no-screen-fw     keep the controller screen's firmware. By default the Solo-NG build
#                        (4.0.0-ng4: full-screen messages, vehicle voltage, NG + version on the waiting screen) is
#                        queued and flashed at the next start (uninstall.sh puts stock back)

#
# What it changes:
#   /opt/solo-openipc/      all programs (an earlier version is backed up first to
#                           /log/solo-openipc-backup/; its settings and keys are kept)
#   /log/solo-openipc/solo-os/   the files that put Open Solo on a new Solo, if this package has them
#   /etc/rc.local           one line that starts boot.sh    (backup *.solo-openipc.bak)
#   /etc/hostapd.conf       only if the Wi-Fi card needs it (wifi-card.sh, backup *.bak-solo-ng);
#                           checked again at every start, so the card can be swapped later
#   /usr/bin/psplash, /3dr.fb.gz   Solo-NG boot picture (stock ones kept as *.bak)
#   /firmware/artoo_4.0.0-ng4.bin  screen firmware (artoo_4.1.0-ng1.bin on Open Solo 4.1.0+), flashed by the stock updater at the next
#                           start (about a minute: keep the controller powered)
#   /etc/init.d/hdmi-osd    Solo Web Utility's own HDMI overlay no longer starts, this package draws
#   and its rc?.d links     it (old-overlay.sh; its look settings are copied at the first install)
#   /etc/inittab            Open Solo 4.0.0 only (4.1.0 has it itself; the HDMI line is never changed):
#                           stm32 and telem_ctrl start with small thread stacks (saves 52 MB of
#                           memory); undoes an older "ground station" install (backup too)
# The controller still boots as a normal Solo controller. Hold A + B for 3 s to switch.
# Undo: sh /opt/solo-openipc/uninstall.sh. Nothing takes effect before a reboot.
#
# R (SOLO_NG_ROOT) is an empty prefix, except in test-package.sh.

R=${SOLO_NG_ROOT:-}
BASE=$R/opt/solo-openipc
HERE=$(cd "$(dirname "$0")" && pwd)
CHECK=0; CONF=; GSKEY=; DRONEKEY=; SPLASH=1; VEH=; SETVEH=0; SCREENFW=1

die() { echo "STOP: $*" >&2; exit 1; }
while [ $# -gt 0 ]; do
    case "$1" in
    --check) CHECK=1 ;;
    --conf) CONF=$2; shift ;;
    --gs-key) GSKEY=$2; shift ;;
    --drone-key) DRONEKEY=$2; shift ;;
    --splash) SPLASH=1 ;;       # the default; kept for older scripts
    --no-splash) SPLASH=0 ;;
    --no-screen-fw) SCREENFW=0 ;;
    --vehicle) VEH=$2; shift
        case "$VEH" in solo|camera|ask) ;; *) die "--vehicle solo, camera or ask" ;; esac ;;
    --set-vehicle) SETVEH=1 ;;
    *) die "unknown option $1 (see the top of install.sh)" ;;
    esac
    shift
done

# ------------------------------------------------------------------ checks
echo "Solo-NG package $(cat "$HERE/VERSION")"
[ "$(id -u)" = 0 ] || die "run it as root"
OSV=$(sed -n 1p $R/VERSION 2>/dev/null)
# Open Solo 4.0.0 or later (4.1.0 adds MAVLink2); compare the numbers, never refuse a newer one
echo "$OSV" | awk -F. '{ exit !($1 ~ /^[0-9]+$/ && $1 >= 4) }' || \
    die "this needs Open Solo 4.0.0 or later, found '$(sed -n 1p $R/VERSION 2>/dev/null)' (setup-controller.ps1 on the PC installs it)"
grep -q controller $R/VERSION || die "this is not a controller (the Solo has its own installer)"
KERNEL=$(uname -r)
case "$KERNEL" in 3.10.17-rt12*) ;; *) die "kernel $KERNEL is not the Open Solo 4.0.0 one" ;; esac
[ "$(python -c 'import sys; print "%d.%d" % sys.version_info[:2]')" = 2.7 ] || die "no Python 2.7"
(cd "$HERE" && md5sum -c MANIFEST.md5 >/dev/null 2>&1) || die "the package is damaged (MANIFEST.md5)"
for f in "$CONF" "$GSKEY" "$DRONEKEY"; do [ -z "$f" ] || [ -s "$f" ] || die "no file $f"; done
for f in "$GSKEY" "$DRONEKEY"; do
    [ -z "$f" ] || [ "$(wc -c < "$f")" = 64 ] || die "$f is not a WFB-NG key (64 bytes)"
done
for f in $R/etc/rc.local $R/etc/inittab; do [ -s $f ] || die "no $f"; done
if [ -e $R/var/run/solo-openipc-ng ]; then
    # OpenIPC mode: only with the radio link paused (settings mode, Preset 1 + Preset 2), which
    # is also how a PC or phone reaches the controller's Wi-Fi then. Never while armed.
    [ -e $R/var/run/solo-openipc-settings ] || \
        die "the controller is in OpenIPC mode: hold Preset 1 + Preset 2 for 3 s (settings mode) first"
    grep -q '^veh_armed=1$' $R/var/run/solo-openipc-rc.status 2>/dev/null && die "the vehicle is ARMED: disarm it first"
    echo "OpenIPC mode, settings mode: the radio link is paused"
fi
D=$R/opt; [ -d $D ] || D=$R/        # a controller fresh from 3DR has no /opt yet
FREE=$(df -k $D 2>/dev/null | awk 'NR > 1 { n = $(NF-2) } END { print n + 0 }')
[ "${FREE:-0}" -gt 20000 ] || die "only $FREE KB free"
if iw phy phy0 info 2>/dev/null | grep -q 'MHz \[161\]'; then CARD=5ghz; else CARD=stock; fi
[ $CARD = 5ghz ] && echo "Wi-Fi card: 2.4 + 5 GHz" || echo "Wi-Fi card: 2.4 GHz only (stock): no OpenIPC 5 GHz mode"

[ -s $BASE/keys/gs.key ] || [ -n "$GSKEY" ] || [ -n "$VEH" ] || \
    echo "note: no radio key yet: WFB-NG needs --gs-key, or make a pair on the settings page"
[ -d $BASE ] && echo "found an earlier version: $(cat $BASE/VERSION 2>/dev/null || echo unknown)"
SCREEN_NOW=$(cat $R/STM_VERSION 2>/dev/null)
# Open Solo 4.1.0+ (MAVLink2 controller) gets the ng additions on the 4.1.0 firmware; ng4 would undo MAVLink2
case "$OSV" in 4.0.*) NGFW=4.0.0-ng4 NGMD5=c05f37f66eb658d9f760598eae4eea5e ;;
               *)     NGFW=4.1.0-ng1 NGMD5=16a0e0261934f9c028aafa4d2cb20515 ;; esac
[ $SCREENFW = 1 ] && [ "$SCREEN_NOW" != $NGFW ] && \
    echo "screen firmware: ${SCREEN_NOW:-unknown} now, $NGFW will be flashed at the next start"
[ $CHECK = 1 ] && { echo "checks OK, nothing changed"; exit 0; }

# ------------------------------------------------------------------ install
umask 022
if [ -d $BASE ]; then
    B=$R/log/solo-openipc-backup
    mkdir -p $B && chmod 700 $B || die "can't create $B"
    T=$B/opt-solo-openipc-$(date +%Y%m%d-%H%M%S).tar.gz
    tar czf $T -C $R/opt solo-openipc && [ -s $T ] || die "backup failed, nothing changed"
    chmod 600 $T                       # it holds the radio keys
    echo "backup: $T"
fi

# Each file next to its old version first, then renamed: never half-written.
(cd "$HERE/files" && find . -type d) | while read d; do mkdir -p "$BASE/$d" || exit 1; done || die "can't create $BASE"
(cd "$HERE/files" && find . -type f) | while read f; do
    [ "$f" = ./etc/openipc.conf ] && continue
    case "$f" in *.sh|./bin/*|*/settings_server.py) m=755 ;; *) m=644 ;; esac
    cp "$HERE/files/$f" "$BASE/$f.new" && chmod $m "$BASE/$f.new" && mv "$BASE/$f.new" "$BASE/$f" || exit 1
done || die "copying failed; the backup (if any) is in /log/solo-openipc-backup"
rm -f $BASE/bin/*.pyc $BASE/web/*.pyc $BASE/bin/*.newc
cp "$HERE/VERSION" $BASE/VERSION
cp "$HERE/uninstall.sh" $BASE/uninstall.sh && chmod 755 $BASE/uninstall.sh

# Settings: this version's file (comments, new keys) with the values from --conf, else
# from the settings already here, else the defaults.
OLD=$CONF
[ -z "$OLD" ] && [ -s $BASE/etc/openipc.conf ] && OLD=$BASE/etc/openipc.conf
python "$HERE/merge_conf.py" "$HERE/files/etc/openipc.conf" $OLD > $BASE/etc/openipc.conf.new || die "settings not merged"
set_new() { sed -i "s|^$1=[^ #]*|$1=$2|" $BASE/etc/openipc.conf.new && grep -q "^$1=$2" $BASE/etc/openipc.conf.new || die "$1 not set"; }
if [ -n "$VEH" ] && { [ -z "$OLD" ] || [ $SETVEH = 1 ]; }; then
    set_new VEHICLE $VEH
    echo "power-on mode: VEHICLE=$VEH"
fi
if [ -z "$OLD" ]; then
    # A link ID of its own (Jon, 2026-12-15): two Solo-NG flyers in range never see each
    # other's video or sticks, and nobody has to set it. A camera the setup flashes gets it
    # too. Updates and --conf keep the one they have (older installs: OpenIPC's 7669206).
    LID=$(python -c 'import random
n = 7669206
while n == 7669206: n = random.SystemRandom().randint(1, 16777215)
print(n)') || die "no link ID"
    set_new LINK_ID $LID
    echo "link ID: $LID (made for this controller)"
    # The look of Solo Web Utility's overlay, if this controller has it.
    for kv in $(SOLO_NG_ROOT=$R sh $BASE/old-overlay.sh settings); do
        grep -q "^${kv%%=*}=" $BASE/etc/openipc.conf.new || echo "$kv" >> $BASE/etc/openipc.conf.new
        set_new ${kv%%=*} ${kv#*=}
        echo "from the old overlay: $kv"
    done
fi
# 2026-12-14: stick rate default 50 -> 100 Hz (Jon). 50 was the old default and maximum.
grep -q '^RC_RATE_HZ=50\([^0-9]\|$\)' $BASE/etc/openipc.conf.new && set_new RC_RATE_HZ 100
# 2026-12-14: video FEC steps from the Solo days -> the camera default (Jon).
grep -q '^FEC_LEVELS="8/12 8/14 8/16"' $BASE/etc/openipc.conf.new && \
    sed -i -e 's|^FEC_LEVELS=.*|FEC_LEVELS="8/9 8/10 8/12 8/14"|' -e 's|^FEC_START=.*|FEC_START=8/12|' $BASE/etc/openipc.conf.new
sh -n $BASE/etc/openipc.conf.new || die "merged settings are not valid shell"
mv $BASE/etc/openipc.conf.new $BASE/etc/openipc.conf

mkdir -p $BASE/keys && chmod 700 $BASE/keys
put_key() { # file, name: an existing different key is kept in keys/old-<time>/
    [ -n "$1" ] || return 0
    if [ -s $BASE/keys/$2 ]; then
        cmp -s "$1" $BASE/keys/$2 && return 0
        o=$BASE/keys/old-$(date +%Y%m%d-%H%M%S); mkdir -p $o && cp -p $BASE/keys/$2 $o/ || die "can't keep the old $2"
    fi
    (umask 077; cp "$1" $BASE/keys/$2.new) && mv $BASE/keys/$2.new $BASE/keys/$2 || die "$2 not installed"
    echo "installed $2"
}
put_key "$GSKEY" gs.key
put_key "$DRONEKEY" drone.key
if [ ! -s $BASE/keys/gs.key ]; then
    put_key $BASE/share/openipc-default-key.bin gs.key
    put_key $BASE/share/openipc-default-key.bin drone.key
    echo "radio key: OpenIPC's public default. Anyone can use it: make your own pair once it all works"
fi

# SoloLink Wi-Fi settings for the card that is fitted (boot.sh checks it again at every start).
echo "Wi-Fi: $(SOLO_NG_ROOT=$R sh $BASE/wifi-card.sh --no-restart)"

# Start at boot, stock Solo controller first (hold A + B to switch).
SOLO_NG_ROOT=$R sh $BASE/install-boot-default.sh >/tmp/solo-ng-boot.txt 2>&1 || \
    { cat /tmp/solo-ng-boot.txt; die "start at boot not set up"; }
grep -q '# solo-openipc$' $R/etc/rc.local || die "the rc.local line is missing"
rm -f /tmp/solo-ng-boot.txt
if [ $SPLASH = 1 ]; then SOLO_NG_ROOT=$R sh $BASE/install-boot-splash.sh >/dev/null || die "boot picture not installed"; fi
# Controller screen firmware (Jon, 2026-12-18: part of the installation). Queued for the stock
# boot-time updater (/etc/rcS.d/S60updateArtoo.sh), which flashes it at the next start when it
# differs from the running one; the stick calibration page is kept. Only replaces a queued
# stock or Solo-NG build, never another firmware someone queued.
if [ $SCREENFW = 1 ] && [ "$SCREEN_NOW" != $NGFW ]; then
    FW=$BASE/firmware/artoo_$NGFW.bin
    echo "$NGMD5  $FW" | md5sum -c - >/dev/null 2>&1 || die "screen firmware damaged (everything else is installed)"
    if [ ! -d $R/firmware ]; then
        echo "note: no /firmware: screen firmware not queued"
    else
        q=$(ls $R/firmware/artoo_*.bin 2>/dev/null)
        for f in $q; do
            case "$(md5sum < $f | cut -d' ' -f1)" in
            076f39e948b9e67ce8ad4df2229082e7|c05f37f66eb658d9f760598eae4eea5e|708195f4080d0dad92865857119c89a9|7003e616270369e8fccf82555833e0aa|1ee55ff7a0fd8d81c54d43d7be316ffb|cd1072df48e08516a4d6001de05e127b|16a0e0261934f9c028aafa4d2cb20515) rm -f $f ;;
            esac
        done
        if ls $R/firmware/artoo_*.bin >/dev/null 2>&1; then
            echo "note: another screen firmware is queued ($(ls $R/firmware/artoo_*.bin)): $NGFW not queued"
        else
            cp $FW $R/firmware/artoo_$NGFW.bin.tmp && mv $R/firmware/artoo_$NGFW.bin.tmp $R/firmware/artoo_$NGFW.bin || \
                die "screen firmware not queued (everything else is installed)"
            echo "screen firmware $NGFW queued: flashed at the next start (keep the controller powered)"
        fi
    fi
fi

# ------------------------------------------------------------------ verify
(cd "$HERE" && grep -v 'files/etc/openipc.conf$' MANIFEST.md5 | grep ' files/' | sed 's| files/| |') > /tmp/solo-ng-verify.md5
(cd $BASE && md5sum -c /tmp/solo-ng-verify.md5) | grep -v ': OK$' && die "installed files differ from the package"
rm -f /tmp/solo-ng-verify.md5
SOLO_NG_ROOT=$R sh $BASE/old-overlay.sh take-over || die "the old HDMI overlay is still set to start"
if [ -d "$HERE/solo-os" ]; then
    S=$R/log/solo-openipc/solo-os
    mkdir -p $R/log/solo-openipc && rm -rf $S.new && cp -R "$HERE/solo-os" $S.new && \
        (cd $S.new && md5sum -c MANIFEST.md5 >/dev/null 2>&1) && rm -rf $S && mv $S.new $S || \
        { rm -rf $S.new; die "the Open Solo files for a new Solo were not copied (everything else is installed)"; }
    echo "for a new Solo: $(cat $S/VERSION)"
fi
sync
echo "installed $(cat $BASE/VERSION). Reboot the controller to use it."
