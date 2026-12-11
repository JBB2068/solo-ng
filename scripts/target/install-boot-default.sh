#!/bin/sh
# Make Solo-NG mode the controller's boot default.
#   sh install-boot-default.sh          install
#   sh install-boot-default.sh --undo   back to stock Open Solo boot
#   sh install-boot-default.sh --check  show what is in effect
#   sh install-boot-default.sh --switch stock Open Solo boot (pairing, stock app and
#                                       HDMI) plus the rc.local hook, for
#                                       BOOT_MODE=stock: hold A + B to switch
#                                       controller and Solo to Solo-NG and back
#                                       (docs/solo-ng-switch.md)
#
# Changes (all in the rw overlay; a factory reset / clean install also undoes them):
#  1. /etc/inittab: comments out (prefix "#solo-openipc# ") the stock entries that
#     video, sticks and the screen don't need:
#       SRVY survey_log      one-off Wi-Fi survey at boot
#       PAIR pair_server.py  Solo pairing; it would write /var/run/solo.ip and
#                            switch to runlevel 4 when a Solo answers
#       APP WIFI STRM HDMI TLM TLG  runlevel-4 (flying with a Solo) daemons:
#                            app_server, logRCUp, app_streamer, hdmiout,
#                            telem_ctrl, tlog
#     Kept: stm32 (screen, sticks, buttons), splash, proc_top/log_temp logs,
#     sshd, hostapd + dnsmasq (SoloLink AP for SSH and the phone), checknet,
#     the STM32 firmware updater (rcS S60updateArtoo).
#  2. /etc/rc.local: one line that runs /opt/solo-openipc/boot.sh.
# Backups: /etc/inittab.solo-openipc.bak, /etc/rc.local.solo-openipc.bak (made once).
# Takes effect at the next boot.
set -e
R=${SOLO_NG_ROOT:-}      # empty, except in package/controller/test-package.sh
TAG="#solo-openipc# "
IDS="SRVY PAIR APP WIFI STRM HDMI TLM TLG"
LINE="[ -x /opt/solo-openipc/boot.sh ] && /opt/solo-openipc/boot.sh || true  # solo-openipc"

case "$1" in
--undo)
    sed -i "s/^$TAG//" $R/etc/inittab
    sed -i '/# solo-openipc$/d' $R/etc/rc.local
    sync
    echo "stock boot restored (reboot to apply); backups kept in $R/etc/*.solo-openipc.bak"
    exit 0 ;;
--check)
    echo "== disabled inittab entries"; grep "^$TAG" $R/etc/inittab || echo "(none)"
    echo "== rc.local hook"; grep "# solo-openipc$" $R/etc/rc.local || echo "(none)"
    exit 0 ;;
"") ;;
--switch) ;;
*) echo "usage: $0 [--undo|--check|--switch]"; exit 1 ;;
esac

[ -x $R/opt/solo-openipc/boot.sh ] || { echo "missing $R/opt/solo-openipc/boot.sh"; exit 1; }
[ -e $R/etc/inittab.solo-openipc.bak ] || cp -p $R/etc/inittab $R/etc/inittab.solo-openipc.bak
[ -e $R/etc/rc.local.solo-openipc.bak ] || cp -p $R/etc/rc.local $R/etc/rc.local.solo-openipc.bak

if [ "$1" = --switch ]; then
    # stock services stay on; solo-ng-mode.sh pauses them while in Solo-NG mode
    sed -i "s/^$TAG//" $R/etc/inittab
    grep -q '^BOOT_MODE=' $R/opt/solo-openipc/etc/openipc.conf || \
        echo "BOOT_MODE=stock" >> $R/opt/solo-openipc/etc/openipc.conf
    sed -i 's/^BOOT_MODE=.*/BOOT_MODE=stock/' $R/opt/solo-openipc/etc/openipc.conf
else
    for id in $IDS; do
        sed -i "s/^$id:/$TAG$id:/" $R/etc/inittab
    done
    # dedicated ground station: stock pairing is off, so BOOT_MODE must be ng
    sed -i 's/^BOOT_MODE=.*/BOOT_MODE=ng/' $R/opt/solo-openipc/etc/openipc.conf
fi

if ! grep -q "# solo-openipc$" $R/etc/rc.local; then
    # insert before the final "exit 0"
    awk -v l="$LINE" '/^exit 0/ && !done { print l; done=1 } { print }' $R/etc/rc.local > $R/etc/rc.local.new
    grep -q "# solo-openipc$" $R/etc/rc.local.new || echo "$LINE" >> $R/etc/rc.local.new
    chmod 755 $R/etc/rc.local.new
    mv $R/etc/rc.local.new $R/etc/rc.local
fi
sync
sh "$0" --check
echo "installed; reboot to apply"
