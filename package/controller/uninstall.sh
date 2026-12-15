#!/bin/sh
# /opt/solo-openipc/uninstall.sh   (3DR Solo controller)
# Take Solo-NG off again: start-up line and boot picture back to stock, then delete
# /opt/solo-openipc. A backup with the settings and radio keys stays in
# /log/solo-openipc-backup/. The controller's own screen firmware (STM32) is not
# changed: if it was flashed, first run  flash-artoo.sh stock  and reboot.
#
#   sh /opt/solo-openipc/uninstall.sh [--remove-logs]     then reboot

R=${SOLO_NG_ROOT:-}
BASE=$R/opt/solo-openipc
die() { echo "STOP: $*" >&2; exit 1; }
[ -d $BASE ] || die "Solo-NG is not installed"
[ -e $R/var/run/solo-openipc-ng ] && die "the controller is in OpenIPC mode: set its power-on mode to Stock SoloLink and restart it first"

B=$R/log/solo-openipc-backup
mkdir -p $B && chmod 700 $B || die "can't create $B"
T=$B/opt-solo-openipc-$(date +%Y%m%d-%H%M%S)-uninstall.tar.gz
tar czf $T -C $R/opt solo-openipc && [ -s $T ] || die "backup failed, nothing removed"
chmod 600 $T
echo "backup: $T"

case "$(readlink $R/usr/bin/psplash 2>/dev/null)" in
*solo-openipc*) SOLO_NG_ROOT=$R sh $BASE/install-boot-splash.sh --undo >/dev/null || die "boot picture not restored" ;;
esac
SOLO_NG_ROOT=$R sh $BASE/install-boot-default.sh --undo || die "start-up line not removed"
# SoloLink Wi-Fi settings: back to the original if the fitted card can use them. If not,
# they stay corrected, or the controller would have no Wi-Fi at all after this.
echo "Wi-Fi: $(SOLO_NG_ROOT=$R sh $BASE/wifi-card.sh --no-restart)"
[ -s $R/etc/hostapd.conf.bak-solo-ng ] && \
    echo "note: for the stock card put back /etc/hostapd.conf.bak-solo-ng (and its .md5) BEFORE a card swap"
rm -f $R/var/run/solo-openipc-web.run $R/var/run/solo-openipc-watch.run
[ "$1" = --remove-logs ] && rm -rf $R/log/solo-openipc
cd /
rm -rf $BASE
sync
echo "removed. Reboot the controller to finish."
