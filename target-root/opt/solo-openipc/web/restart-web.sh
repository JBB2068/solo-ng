#!/bin/sh
# Restart the phone settings server (after deploying a new version).
BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
rm -f /var/run/solo-openipc-web.run
for p in $(ps | grep '[s]ettings_server.py' | awk '{print $1}'); do kill $p; done
sleep 3
touch /var/run/solo-openipc-web.run
(
    while [ -e /var/run/solo-openipc-web.run ]; do
        python $BASE/web/settings_server.py >>$LOG_DIR/web.log 2>&1
        sleep 2
    done
) >/dev/null 2>&1 &
echo "settings server restarted"
