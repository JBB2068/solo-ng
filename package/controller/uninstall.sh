#!/bin/sh
# /opt/solo-openipc/uninstall.sh   (3DR Solo controller)
# Take Solo-NG off again: start-up line and boot picture back to stock, then delete
# /opt/solo-openipc. A backup with the settings and radio keys stays in
# /log/solo-openipc-backup/. A Solo-NG screen firmware (STM32, *-ng*) is swapped back to the
# stock one of the installed Open Solo at the next start (the stock updater flashes it): the
# image's own /firmware/artoo_<version>.bin (4.1.0 has one), else the package's stock 4.0.0 on 4.0.x.
# One queued by the install and not flashed yet is taken out again.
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
SOLO_NG_ROOT=$R sh $BASE/old-overlay.sh give-back || echo "note: Solo Web Utility's HDMI overlay was not put back: install it again on its Controller tab"
# SoloLink Wi-Fi settings: back to the original if the fitted card can use them. If not,
# they stay corrected, or the controller would have no Wi-Fi at all after this.
echo "Wi-Fi: $(SOLO_NG_ROOT=$R sh $BASE/wifi-card.sh --no-restart)"
[ -s $R/etc/hostapd.conf.bak-solo-ng ] && \
    echo "note: for the stock card put back /etc/hostapd.conf.bak-solo-ng (and its .md5) BEFORE a card swap"
for f in $R/firmware/artoo_*.bin; do       # Solo-NG builds only, never stock or someone else's
    [ -f "$f" ] || continue
    case "$(md5sum < $f | cut -d' ' -f1)" in
    c05f37f66eb658d9f760598eae4eea5e|708195f4080d0dad92865857119c89a9|7003e616270369e8fccf82555833e0aa|1ee55ff7a0fd8d81c54d43d7be316ffb|cd1072df48e08516a4d6001de05e127b|16a0e0261934f9c028aafa4d2cb20515)
        rm -f $f; echo "screen firmware: the queued Solo-NG build taken out again" ;;
    esac
done
SCREEN=$(cat $R/STM_VERSION 2>/dev/null)
case "$SCREEN" in
*-ng*)
    STOCK=$(ls $R/mnt/rootfs.ro/firmware/artoo_*.bin 2>/dev/null | grep -v '/artoo_[^/]*-ng[^/]*\.bin$' | head -n 1)
    case "$(sed -n 1p $R/VERSION 2>/dev/null)" in 4.0.*) [ -n "$STOCK" ] || STOCK=$BASE/firmware/artoo_4.0.0.bin ;; esac
    if [ -s "$STOCK" ] && [ -d $R/firmware ] && ! ls $R/firmware/artoo_*.bin >/dev/null 2>&1; then
        n=$(basename $STOCK)
        cp $STOCK $R/firmware/$n.tmp && mv $R/firmware/$n.tmp $R/firmware/$n && \
            echo "screen firmware: stock ${n#artoo_} queued, flashed at the next start (keep the controller powered)"
    else
        echo "note: the screen keeps $SCREEN (no stock firmware queued)"
    fi ;;
esac
rm -f $R/var/run/solo-openipc-web.run $R/var/run/solo-openipc-watch.run $R/var/run/solo-openipc-front.run
rm -rf $R/log/solo-openipc/solo-os      # 80 MB, comes with the package
[ "$1" = --remove-logs ] && rm -rf $R/log/solo-openipc
cd /
rm -rf $BASE
sync
echo "removed. Reboot the controller to finish."
