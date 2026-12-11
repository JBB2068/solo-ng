#!/bin/sh
# Start the Solo's switch listener (air-boot.sh -> bin/air_ctl.py) at every boot.
#   sh install-air-boot.sh          install (one line in /etc/rc.local)
#   sh install-air-boot.sh --undo   remove that line
#   sh install-air-boot.sh --check  show it
# Backup: /etc/rc.local.solo-openipc.bak (made once). The Solo still boots into
# stock SoloLink; nothing else under /etc changes.
set -e
R=${SOLO_NG_ROOT:-}      # empty, except in tests
LINE="[ -x /opt/solo-openipc/air-boot.sh ] && /opt/solo-openipc/air-boot.sh || true  # solo-openipc"

case "$1" in
--undo)
    sed -i '/# solo-openipc$/d' $R/etc/rc.local
    sync
    echo "removed; backup kept in $R/etc/rc.local.solo-openipc.bak"
    exit 0 ;;
--check)
    grep "# solo-openipc$" $R/etc/rc.local || echo "(not installed)"
    exit 0 ;;
"") ;;
*) echo "usage: $0 [--undo|--check]"; exit 1 ;;
esac

[ -x $R/opt/solo-openipc/air-boot.sh ] || { echo "missing /opt/solo-openipc/air-boot.sh"; exit 1; }
[ -e $R/etc/rc.local.solo-openipc.bak ] || cp -p $R/etc/rc.local $R/etc/rc.local.solo-openipc.bak
if ! grep -q "# solo-openipc$" $R/etc/rc.local; then
    awk -v l="$LINE" '/^exit 0/ && !done { print l; done=1 } { print }' $R/etc/rc.local > $R/etc/rc.local.new
    grep -q "# solo-openipc$" $R/etc/rc.local.new || echo "$LINE" >> $R/etc/rc.local.new
    chmod 755 $R/etc/rc.local.new
    mv $R/etc/rc.local.new $R/etc/rc.local
fi
sync
sh "$0" --check
echo "installed; starts at the next boot (or run /opt/solo-openipc/air-boot.sh now)"
