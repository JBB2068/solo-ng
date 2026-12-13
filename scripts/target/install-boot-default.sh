#!/bin/sh
# Hook Solo-NG into the controller's boot.
#   sh install-boot-default.sh          install
#   sh install-boot-default.sh --undo   back to stock Open Solo boot
#   sh install-boot-default.sh --check  show what is in effect
#   (--switch is accepted as the old name of a plain install)
#
# The controller always boots as a normal 3DR Solo controller (pairing, stock
# app, HDMI); boot.sh starts the A + B watcher and, for VEHICLE=camera or ask,
# the OpenIPC camera mode (docs/vehicle-choice.md).
# Changes (all in the rw overlay; a factory reset / clean install also undoes them):
#  1. /etc/rc.local: one line that runs /opt/solo-openipc/boot.sh.
#  2. /etc/inittab: re-enables stock entries an older install commented out
#     (prefix "#solo-openipc# ", the removed dedicated ground-station boot).
# Backups: /etc/inittab.solo-openipc.bak, /etc/rc.local.solo-openipc.bak (made once).
# Takes effect at the next boot.
set -e
R=${SOLO_NG_ROOT:-}      # empty, except in package/controller/test-package.sh
TAG="#solo-openipc# "
LINE="[ -x /opt/solo-openipc/boot.sh ] && /opt/solo-openipc/boot.sh || true  # solo-openipc"

case "$1" in
--undo)
    sed -i "s/^$TAG//" $R/etc/inittab
    sed -i '/# solo-openipc$/d' $R/etc/rc.local
    sync
    echo "stock boot restored (reboot to apply); backups kept in $R/etc/*.solo-openipc.bak"
    exit 0 ;;
--check)
    echo "== disabled inittab entries (old installs only)"; grep "^$TAG" $R/etc/inittab || echo "(none)"
    echo "== rc.local hook"; grep "# solo-openipc$" $R/etc/rc.local || echo "(none)"
    exit 0 ;;
""|--switch) ;;
*) echo "usage: $0 [--undo|--check|--switch]"; exit 1 ;;
esac

[ -x $R/opt/solo-openipc/boot.sh ] || { echo "missing $R/opt/solo-openipc/boot.sh"; exit 1; }
[ -e $R/etc/inittab.solo-openipc.bak ] || cp -p $R/etc/inittab $R/etc/inittab.solo-openipc.bak
[ -e $R/etc/rc.local.solo-openipc.bak ] || cp -p $R/etc/rc.local $R/etc/rc.local.solo-openipc.bak

# stock services stay on; solo-ng-mode.sh pauses them while in camera mode
sed -i "s/^$TAG//" $R/etc/inittab
# BOOT_MODE / BOOT_VIDEO (dedicated ground-station boot) were removed on 2026-12-13
sed -i '/^BOOT_MODE=/d; /^BOOT_VIDEO=/d; /^# BOOT_MODE/d' $R/opt/solo-openipc/etc/openipc.conf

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
