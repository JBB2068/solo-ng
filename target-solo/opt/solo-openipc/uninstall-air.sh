#!/bin/sh
# /opt/solo-openipc/uninstall-air.sh   (3DR Solo drone)
# Remove everything deploy-solo.cmd installed: stops air mode first (which
# refuses while armed), then deletes /opt/solo-openipc and the logs.
# The start-up line in /etc/rc.local goes too (install-air-boot.sh --undo). Nothing
# else outside /opt/solo-openipc, /log/solo-openipc and /var/run was ever changed.
#
#   sh /opt/solo-openipc/uninstall-air.sh [--keep-logs]

BASE=/opt/solo-openipc
. $BASE/etc/air.conf
. $BASE/lib-air.sh

if [ -e $AIR_RUN ]; then
    $BASE/stop-air.sh || { echo "stop-air.sh refused (vehicle armed?); nothing removed"; exit 1; }
fi
[ "$1" = --keep-logs ] || rm -rf "$LOG_DIR"
rm -f $AIR_STATUS $PIDDIR/solo-openipc-*
sh $BASE/install-air-boot.sh --undo
cd /
rm -rf $BASE
echo "removed $BASE"
