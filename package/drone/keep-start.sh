#!/bin/sh
# Runs at every start of the Solo, from /etc/rc.local (install.sh puts the line there). An Open Solo update
# deletes the changed /etc/inittab, and with it the line that starts this program: put it back. Nothing is
# written when the line is there.
R=${SOLO_DRONE_ROOT:-}
. $R/log/SoloWebUtility2/common.sh
[ -s $R/etc/inittab ] && [ -f $R/log/SoloWebUtility2/solo_web_app.py ] || exit 0
for l in $R/usr/bin/SoloWebUtility2 $R/home/root/SoloWebUtility2; do
    [ -e $l ] || [ -L $l ] || ln -s /log/SoloWebUtility2 $l
done
grep -q '^SWU:' $R/etc/inittab && exit 0
add_inittab || exit 1
echo "$(date '+%Y-%m-%d %H:%M:%S') [start] the start line was gone from /etc/inittab (Open Solo update?): put back" >> $R/log/solowebutility.log
sync
[ -n "$R" ] || telinit q 2>/dev/null || kill -HUP 1
