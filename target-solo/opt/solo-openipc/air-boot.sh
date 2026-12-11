#!/bin/sh
# /opt/solo-openipc/air-boot.sh  (3DR Solo drone)
# Run from /etc/rc.local (install-air-boot.sh). Starts bin/air_ctl.py, the Solo's
# half of the Solo / Solo-NG switch, and restarts it if it exits. The Solo always
# boots into stock SoloLink; air_ctl.py switches it when the controller asks.
# To skip for one boot: touch /opt/solo-openipc/etc/no-boot

BASE=/opt/solo-openipc
. $BASE/etc/air.conf
RUN=/var/run/solo-openipc-air-ctl.run
mkdir -p $LOG_DIR
[ -e $BASE/etc/no-boot ] && { echo "$(date) skipped: etc/no-boot" >> $LOG_DIR/air-boot.log; exit 0; }
# rc.local can run again on a runlevel change: start only once per boot.
[ -e $RUN ] && exit 0
touch $RUN
(
    while [ -e $RUN ]; do
        python $BASE/bin/air_ctl.py >> $LOG_DIR/air_ctl.log 2>&1
        sleep 2
    done
) </dev/null >/dev/null 2>&1 &
echo "$(date) air_ctl loop pid $!" >> $LOG_DIR/air-boot.log
exit 0
