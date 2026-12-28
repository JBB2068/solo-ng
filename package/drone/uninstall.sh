#!/bin/sh
# Takes the drone package (or an earlier Solo Web Utility) off the Solo: sh uninstall.sh [JOB]
# The program folder moves to /log/solo-drone-backup/removed, with the password and saved data in it.
# Open Solo, its settings and the firmware files in /log/firmware stay as they are.
R=${SOLO_DRONE_ROOT:-}
URL=${SOLO_DRONE_URL:-http://127.0.0.1}
WAIT=${SOLO_DRONE_WAIT:-90}
JOB=${1:-manual}
HERE=$(cd "$(dirname "$0")" && pwd)
APP=$R/log/SoloWebUtility2
BAK=$R/log/solo-drone-backup
STATUS=$R/log/solo-drone-install.status
. "$HERE/common.sh"

say "run" "checking"
[ "$(id -u)" = 0 ] || die "run it as root"
B=$(busy); [ -z "$B" ] || die "$B. Wait until it has finished"
say "run" "removing"
[ -e $R/etc/inittab.solo-drone.bak ] || cp -p $R/etc/inittab $R/etc/inittab.solo-drone.bak
take_out_inittab
old_rc_local
mkdir -p $BAK && rm -rf $BAK/removed
for d in $APP $R/usr/bin/SoloWebUtility2; do
    if [ -d $d ] && [ ! -L $d ]; then
        if [ -e $BAK/removed ]; then rm -rf $d; else cp -pR $d $BAK/removed && rm -rf $d || die "could not move $d"; fi
    fi
done
rm -f $R/usr/bin/SoloWebUtility2 $R/home/root/SoloWebUtility2
sync; restart
n=0
while [ -n "$(app_pids)" ] && [ $n -lt 10 ]; do sleep 1; n=$((n + 1)); done
for p in $(app_pids); do kill -9 $p 2>/dev/null; done
say "ok" "removed"