#!/bin/sh
# Solo-NG install package for a 3DR Solo controller on Open Solo 4.0.0.
# Run as root on the controller, from the unpacked package folder:
#
#   sh install.sh --check              only the checks below, change nothing
#   sh install.sh                      install or update
#     --conf FILE        take the settings from another controller's openipc.conf
#     --gs-key FILE      radio key of the controller (gs.key); not part of the package
#     --drone-key FILE   the matching drone.key (lets the controller check / update the Solo)
#     --vehicle solo|camera   what it will fly. Only fills in what is not there yet:
#                        new settings: solo = WFB-NG channel 1 (2.4 GHz), camera = start in
#                        OpenIPC camera mode; no radio key yet: solo = a new private pair is
#                        made, camera = OpenIPC's public default key (what cameras come with)
#     --splash           Solo-NG picture on HDMI while booting

#
# What it changes:
#   /opt/solo-openipc/      all programs (an earlier version is backed up first to
#                           /log/solo-openipc-backup/; its settings and keys are kept)
#   /etc/rc.local           one line that starts boot.sh    (backup *.solo-openipc.bak)
#   /etc/hostapd.conf       only if the Wi-Fi card needs it (wifi-card.sh, backup *.bak-solo-ng);
#                           checked again at every start, so the card can be swapped later
#   /etc/inittab            only undoes an older "ground station" install (backup too)
# The controller still boots as a normal Solo controller. Hold A + B for 3 s to switch.
# Undo: sh /opt/solo-openipc/uninstall.sh. Nothing takes effect before a reboot.
#
# R (SOLO_NG_ROOT) is an empty prefix, except in test-package.sh.

R=${SOLO_NG_ROOT:-}
BASE=$R/opt/solo-openipc
HERE=$(cd "$(dirname "$0")" && pwd)
CHECK=0; CONF=; GSKEY=; DRONEKEY=; SPLASH=0; VEH=

die() { echo "STOP: $*" >&2; exit 1; }
while [ $# -gt 0 ]; do
    case "$1" in
    --check) CHECK=1 ;;
    --conf) CONF=$2; shift ;;
    --gs-key) GSKEY=$2; shift ;;
    --drone-key) DRONEKEY=$2; shift ;;
    --splash) SPLASH=1 ;;
    --vehicle) VEH=$2; shift
        case "$VEH" in solo|camera) ;; *) die "--vehicle solo or camera" ;; esac ;;
    *) die "unknown option $1 (see the top of install.sh)" ;;
    esac
    shift
done

# ------------------------------------------------------------------ checks
echo "Solo-NG package $(cat "$HERE/VERSION")"
[ "$(id -u)" = 0 ] || die "run it as root"
[ "$(sed -n 1p $R/VERSION 2>/dev/null)" = 4.0.0 ] || \
    die "this needs Open Solo 4.0.0, found '$(sed -n 1p $R/VERSION 2>/dev/null)' (setup-controller.ps1 on the PC installs it)"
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
[ -e $R/var/run/solo-openipc-ng ] && die "the controller is in WFB-NG mode: hold A + B to go back first"
D=$R/opt; [ -d $D ] || D=$R/        # a controller fresh from 3DR has no /opt yet
FREE=$(df -k $D 2>/dev/null | awk 'NR > 1 { n = $(NF-2) } END { print n + 0 }')
[ "${FREE:-0}" -gt 20000 ] || die "only $FREE KB free"
if iw phy phy0 info 2>/dev/null | grep -q 'MHz \[161\]'; then CARD=5ghz; else CARD=stock; fi
[ $CARD = 5ghz ] && echo "Wi-Fi card: 2.4 + 5 GHz" || echo "Wi-Fi card: 2.4 GHz only (stock): no OpenIPC 5 GHz mode"

[ -s $BASE/keys/gs.key ] || [ -n "$GSKEY" ] || [ -n "$VEH" ] || \
    echo "note: no radio key yet: WFB-NG needs --gs-key, or make a pair on the settings page"
[ -d $BASE ] && echo "found an earlier version: $(cat $BASE/VERSION 2>/dev/null || echo unknown)"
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
if [ -z "$OLD" ]; then
    case "$VEH" in
    solo)   set_new CHANNEL 1; set_new VEHICLE solo ;;
    camera) set_new VEHICLE camera ;;
    esac
fi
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
    case "$VEH" in
    solo)
        (umask 077; cd $BASE/keys && $BASE/bin/wfb_keygen >/dev/null 2>&1) && [ -s $BASE/keys/drone.key ] || die "no key pair made"
        echo "made a new private radio key pair" ;;
    camera)
        put_key $BASE/share/openipc-default-key.bin gs.key
        put_key $BASE/share/openipc-default-key.bin drone.key
        echo "radio key: OpenIPC's public default. Anyone can use it: make your own pair once it all works" ;;
    esac
fi

# SoloLink Wi-Fi settings for the card that is fitted (boot.sh checks it again at every start).
echo "Wi-Fi: $(SOLO_NG_ROOT=$R sh $BASE/wifi-card.sh --no-restart)"

# Start at boot, stock Solo controller first (hold A + B to switch).
SOLO_NG_ROOT=$R sh $BASE/install-boot-default.sh --switch >/tmp/solo-ng-boot.txt 2>&1 || \
    { cat /tmp/solo-ng-boot.txt; die "start at boot not set up"; }
grep -q '# solo-openipc$' $R/etc/rc.local || die "the rc.local line is missing"
rm -f /tmp/solo-ng-boot.txt
if [ $SPLASH = 1 ]; then SOLO_NG_ROOT=$R sh $BASE/install-boot-splash.sh >/dev/null || die "boot picture not installed"; fi

# ------------------------------------------------------------------ verify
(cd "$HERE" && grep -v 'files/etc/openipc.conf$' MANIFEST.md5 | grep ' files/' | sed 's| files/| |') > /tmp/solo-ng-verify.md5
(cd $BASE && md5sum -c /tmp/solo-ng-verify.md5) | grep -v ': OK$' && die "installed files differ from the package"
rm -f /tmp/solo-ng-verify.md5
sync
echo "installed $(cat $BASE/VERSION). Reboot the controller to use it."
