#!/bin/sh
# /opt/solo-openipc/test-armed-guard.sh - settings mode must be refused while armed (~20 s).
# Plays a fake vehicle into the bridge's downlink port: ARMED, then silence (link
# loss: still armed), then DISARMED. Checks settings-mode.sh and the web API.
# Safe without the 5 GHz card: "on" keeps the AP, "off" stays on the AP.
BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
. $BASE/lib.sh
$BASE/start-rc.sh --no-radio
sleep 2
vehicle() {  # $1 = base_mode, $2 = seconds
python - $MAV_DOWNLINK_PORT $1 $2 <<'EOF'
import socket, sys, time
from pymavlink.dialects.v10 import ardupilotmega as mav
port, base, secs = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
v = mav.MAVLink(None, 1, 1); s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
t0 = time.time()
while time.time() - t0 < secs:
    s.sendto(v.heartbeat_encode(2, 3, base, 5, 4, 3).pack(v), ("127.0.0.1", port))
    time.sleep(0.5)
EOF
}
api() {  # $1 = path, $2 = json body; prints the HTTP status
python - "$1" "$2" <<'EOF'
import sys, urllib2
try:
    print urllib2.urlopen(urllib2.Request("http://127.0.0.1:8080" + sys.argv[1], sys.argv[2],
                          {"Content-Type": "application/json"}), timeout=5).getcode()
except urllib2.HTTPError, e:
    print e.code, e.read()
EOF
}
check() {  # $1 = label
    echo "-- $1: $(grep veh_armed /var/run/solo-openipc-rc.status)"
    sh $BASE/settings-mode.sh on; rc=$?
    echo "   settings-mode on  -> exit $rc ($(sh $BASE/settings-mode.sh status))"
    sh $BASE/settings-mode.sh off >/dev/null
    echo "   api mode settings -> $(api /api/mode '{"mode":"settings"}')"
    echo "   api apply         -> $(api /api/apply '{}')"
    sleep 3; sh $BASE/settings-mode.sh off   # undo any accepted request
}
vehicle 209 4; check "armed"
sleep 3; check "link lost after armed"
vehicle 81 3; check "disarmed"
sleep 3
$BASE/start-rc.sh --no-radio
echo "-- log:"; grep -e armed -e "=== settings-mode" $LOG_DIR/settings-mode.log | tail -n 8
