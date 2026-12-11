#!/bin/sh
# Install Open Solo 4.0.0 on a 3DR Solo controller that runs something older. Only for a
# controller without a Solo, or whose Solo is up to date: SoloWebUtility2 updates a pair.
# Started by scripts/host/setup-controller.ps1, in two steps with the upload in between:
#
#   sh update-opensolo.sh prepare     checks, then empties /log/updates
#   (the image goes to /log/updates/3dr-controller.tar.gz)
#   sh update-opensolo.sh start       checks the image, then restarts into the update
#
# This is a clean install: settings, logs, SSH keys and /opt on the controller are erased.
# The restart writes the system (~6 min) and the controller's own screen firmware (STM32).
# The controller must not lose power in that time. The factory image (p1) is not touched.
#
# The flags are set by hand, as on the first controller on 2026-12-02: the old 0.6.12
# "sololink_config --update-apply" ignores --reset and deletes RESETSETTINGS.

R=${SOLO_NG_ROOT:-}      # empty, except in tests
MD5=5dc6ebaca3776cd4d23d5384861ac0ae      # 3dr-controller.tar.gz, Open Solo 4.0.0
U=$R/log/updates
IMG=3dr-controller.tar.gz
die() { echo "STOP: $*" >&2; exit 1; }

V=$(sed -n 1p $R/VERSION 2>/dev/null)
[ -n "$V" ] || die "no /VERSION: is this a 3DR Solo controller?"
grep -q controller $R/VERSION || die "this is not a controller; the Solo needs its own image"
[ "$V" = 4.0.0 ] && die "Open Solo 4.0.0 is already installed"

case "$1" in
prepare)
    FREE=$(df -k $R/log | awk 'NR > 1 { n = $(NF-2) } END { print n + 0 }')
    [ "${FREE:-0}" -gt 400000 ] || die "only $FREE KB free in /log"
    sololink_config --update-prepare sololink || die "update-prepare failed, nothing changed"
    [ -d $U ] || mkdir -p $U || die "no $U"
    echo "ready for the image (now on $V)"
    ;;
start)
    [ -s $U/$IMG ] || die "no image in $U"
    S=$(md5sum < $U/$IMG | cut -d' ' -f1)
    [ "$S" = $MD5 ] || { rm -f $U/$IMG; die "the image is damaged or not Open Solo 4.0.0 ($S): nothing changed"; }
    echo "$MD5  $IMG" > $U/$IMG.md5
    sync
    # What sololink_config's update_apply does, but with the clean-install flag kept.
    rm -f $R/mnt/rootfs.rw/etc/inittab $R/mnt/rootfs.rw/*VERSION* \
          $U/FACTORYRESET $U/UPDATEFAILED $U/READY
    touch $U/RESETSETTINGS $U/UPDATE && sync
    [ -f $U/UPDATE ] && [ -f $U/RESETSETTINGS ] || { rm -f $U/UPDATE $U/RESETSETTINGS; die "update flags not set"; }
    updater_msg.py start >/dev/null 2>&1      # "Updating" on the controller's screen
    echo "UPDATE STARTED"
    (sleep 2; shutdown -r now) >/dev/null 2>&1 &
    ;;
*) die "usage: $0 prepare|start" ;;
esac
