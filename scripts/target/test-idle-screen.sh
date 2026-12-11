#!/bin/sh
# /opt/solo-openipc/test-idle-screen.sh - checks the bridge's idle screen logic (~80 s).
#  0-20 s  no vehicle            -> idle screen ("Solo-NG GS", pre-flight screen)
# 20-30 s  fake DISARMED vehicle -> idle off while it is heard
# 30-45 s  silence               -> idle back on ~10 s after it went quiet
# 45-55 s  fake ARMED vehicle    -> idle off
# 55-80 s  silence               -> idle stays off ("Signal Lost", then "Waiting for Solo")
BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
$BASE/start-rc.sh --no-radio
st() { echo "t=$1 s: $(grep -e idle_screen -e stm32_up /var/run/solo-openipc-rc.status | tr '\n' ' ')"; }
vehicle() {  # $1 = base_mode, $2 = seconds
python - $MAV_DOWNLINK_PORT $1 $2 <<'EOF'
import socket, sys, time
from pymavlink.dialects.v10 import ardupilotmega as mav
port, base, secs = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
v = mav.MAVLink(None, 1, 1); s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
t0 = time.time()
while time.time() - t0 < secs:
    s.sendto(v.heartbeat_encode(2, 3, base, 5, 4, 3).pack(v) +
             v.sys_status_encode(0, 0, 0, 0, 16000, 0, 0, 0, 0, 0, 0, 0, 75).pack(v), ("127.0.0.1", port))
    time.sleep(0.5)
EOF
}
sleep 18; st 18
vehicle 81 10; st 30
sleep 3; st 33
sleep 10; st 43
vehicle 209 10; st 55
sleep 15; st 70
sleep 10; st 80
$BASE/stop-rc.sh
