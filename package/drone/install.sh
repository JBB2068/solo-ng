#!/bin/sh
# Drone package: the part of Solo Web Utility that has to run on the Solo (Open Solo 4.0.0 or later). The website
# itself is on the controller.
# The controller copies it here and starts this (bin/drone_pkg.py there); it then runs on its own,
# so a dropped Wi-Fi link can't stop it halfway.
#
#   sh install.sh [JOB]     JOB: the controller's name for this run, put in the status file
#
#   /log/SoloWebUtility2             the program (links from /usr/bin and /home/root, as before)
#   /log/solo-drone-backup/          the version before (the newest two are kept)
#   /etc/inittab                     one line that starts it (backup inittab.solo-drone.bak)
#   /etc/rc.local                    one line that puts the inittab line back after an Open Solo update
#                                    (keep-start.sh); an old start line of the Utility is taken out
#   /log/solo-drone-install.status   "JOB run|ok|failed text"
# Kept: the password, the logins, the saved parameter list, the button settings backups.
# The new version is put together next to the old one and swapped in. If its page does not
# answer, the old one goes back. In /log/firmware the program itself replaces older files the Utility shipped.
#
# R (SOLO_DRONE_ROOT), URL and WAIT are only for scripts/host/test-drone-package.py.

R=${SOLO_DRONE_ROOT:-}
URL=${SOLO_DRONE_URL:-http://127.0.0.1}
WAIT=${SOLO_DRONE_WAIT:-90}
JOB=${1:-manual}
HERE=$(cd "$(dirname "$0")" && pwd)
APP=$R/log/SoloWebUtility2
BAK=$R/log/solo-drone-backup
STATUS=$R/log/solo-drone-install.status
KEEP="auth.json solo_sessions.json solo.param extSettings.local.conf backups"
. "$HERE/common.sh"

say "run" "checking"
[ "$(id -u)" = 0 ] || die "run it as root"
sed -n 1p $R/VERSION 2>/dev/null | awk -F. '{ ok = ($1 ~ /^[0-9]+$/ && $1 >= 4) } END { exit !ok }' || \
    die "the Solo needs Open Solo 4.0.0 or later first"
grep -q '^3dr-solo-' $R/VERSION || die "this is not a Solo"
(cd "$HERE" && md5sum -c MANIFEST.md5 >/dev/null 2>&1) || die "the package is damaged"
FREE=$(df -k $R/log | awk 'NR > 1 { n = $(NF-2) } END { print n + 0 }')
[ "${FREE:-0}" -gt 50000 ] || die "only $FREE KB free on the Solo"
B=$(busy); [ -z "$B" ] || die "$B. Wait until it has finished"

say "run" "unpacking"
rm -rf $APP.new
mkdir -p $APP.new $BAK && cp -R "$HERE/files/." $APP.new/ || die "copying failed"
# The program as it is now: a folder in /log, or in /usr/bin when it came with an Open Solo image.
OLD=
for d in $APP $R/usr/bin/SoloWebUtility2; do [ -d $d ] && [ -z "$OLD" ] && OLD=$d; done
if [ -n "$OLD" ]; then
    for f in $KEEP; do
        [ -e $OLD/$f ] || continue
        rm -rf $APP.new/$f && cp -pR $OLD/$f $APP.new/ || die "could not keep $f"
    done
fi
cp "$HERE/VERSION" $APP.new/DRONE_PACKAGE
mkdir -p $R/log/firmware
ln -s /log/firmware $APP.new/firmware || die "no link to the firmware folder"
mkdir -p $APP.new/shipped_firmware/protected      # /log/firmware has the same files under these names too
for c in CubeSolo CubeGreen; do
    ln -s ../arducopter_${c}_4.7.3.apj $APP.new/shipped_firmware/protected/arducopter_${c}_4.7.3_SIYI-resolution.apj
done
find $APP.new -name '*.py' | while read f; do
    python -c 'import sys; compile(open(sys.argv[1]).read(), sys.argv[1], "exec")' "$f" >/dev/null 2>&1 || { echo "$f"; break; }
done > $APP.bad
[ ! -s $APP.bad ] || { F=$(cat $APP.bad); rm -rf $APP.new $APP.bad; die "${F##*/} does not run on this Solo"; }
rm -f $APP.bad; chmod -R u+rwX,go+rX $APP.new; sync

say "run" "installing"
KEPT=
if [ -d $APP ]; then
    KEPT=$BAK/SoloWebUtility2-$(date +%Y%m%d-%H%M%S)
    mv $APP $KEPT || die "could not put the old version aside"
fi
mv $APP.new $APP || { [ -z "$KEPT" ] || mv $KEPT $APP; die "could not put the new version in place"; }
NEWLINE=
for l in $R/usr/bin/SoloWebUtility2 $R/home/root/SoloWebUtility2; do
    mkdir -p "${l%/*}"
    if [ -d $l ] && [ ! -L $l ]; then       # the copy that came with an Open Solo image
        mkdir -p $BAK/image && rm -rf $BAK/image/* && cp -pR $l $BAK/image/ && rm -rf $l
    fi
    ln -sfn /log/SoloWebUtility2 $l
done
if ! grep -q '^SWU:' $R/etc/inittab; then
    [ -e $R/etc/inittab.solo-drone.bak ] || cp -p $R/etc/inittab $R/etc/inittab.solo-drone.bak
    add_inittab && NEWLINE=1
fi
old_rc_local
sync; restart

say "run" "starting"
if ! answers; then
    # back to how it was
    rm -rf $APP
    if [ -n "$KEPT" ]; then
        mv $KEPT $APP; add_rc_local; sync; restart
        die "the new version did not start, so the earlier one is back"
    fi
    [ -z "$NEWLINE" ] || take_out_inittab
    sync; restart
    die "it did not start on this Solo and was taken off again"
fi
add_rc_local
# two versions back is enough
ls -d $BAK/SoloWebUtility2-* 2>/dev/null | sort | sed -e '$d' | sed -e '$d' | while read d; do rm -rf "$d"; done
sync
say "ok" "installed $(cat $APP/DRONE_PACKAGE)"