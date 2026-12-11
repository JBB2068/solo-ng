#!/bin/sh
# cycletest.sh ROUNDS [SECONDS]   copy to /tmp, run: setsid sh /tmp/cycletest.sh 10 35 &   (controller, bench only, vehicle disarmed, props off)
# Round trips Solo mode -> Solo-NG -> Solo mode, as holding A + B does. Stops at the first
# round that doesn't come back. Log: /log/solo-openipc/cycletest.log
BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf 2>/dev/null
. $BASE/lib.sh
exec >>$LOG_DIR/cycletest.log 2>&1
N=${1:-1}; HOLD=${2:-35}
ready() {
    s=$(cat /var/run/solo.ip 2>/dev/null)
    [ -n "$s" ] && [ "$s" != 127.0.0.1 ] && [ "$(runlevel | awk '{print $2}')" = 4 ] && ping -c 1 -W 1 $s >/dev/null 2>&1
}
wait_ready() { t0=$(date +%s); while ! ready; do [ $(($(date +%s) - t0)) -gt 150 ] && return 1; sleep 1; done; echo "  Solo mode ready after $(($(date +%s) - t0)) s"; }
sum() { # file, first line: seconds, seconds with packets, first second with packets, packets, fec recovered, lost
    tail -n +$2 $1 | awk '$2=="PKT"{split($3,p,":"); n++; if(p[1]>0){z++; if(!f)f=n}; a+=p[1]; r+=p[5]; l+=p[6]} END{printf "%d s, %d with packets (first at %d), %d packets, fec %d, lost %d\n",n,z,f,a,r,l}'
}
echo "=== cycletest $(date) rounds=$N hold=$HOLD"
k=1
while [ $k -le $N ]; do
    echo "--- round $k $(date +%T)"
    wait_ready || { echo "STOP: Solo not back in Solo mode"; exit 1; }
    sleep 12
    v=$(($(wc -l < $LOG_DIR/wfb_rx-video.log) + 1)); m=$(($(wc -l < $LOG_DIR/wfb_rx-mav.log) + 1))
    t1=$(date +%s)
    sh $BASE/solo-ng-mode.sh ng; rc=$?
    echo "  ng exit $rc after $(($(date +%s) - t1)) s"
    if [ $rc != 0 ]; then tail -n 4 $LOG_DIR/solo-ng-mode.log; sleep 20; k=$((k + 1)); continue; fi
    sleep $HOLD
    echo "  video: $(sum $LOG_DIR/wfb_rx-video.log $v)"
    echo "  telem: $(sum $LOG_DIR/wfb_rx-mav.log $m)"
    grep -E 'veh_armed|cpu_temp|temp' /var/run/solo-openipc-rc.status | tr '\n' ' '; echo
    vehicle_armed && { echo "STOP: armed"; exit 1; }
    python - <<'EOF'
import socket, struct, sys, time
sys.dont_write_bytecode = True
sys.path.insert(0, "/opt/solo-openipc/bin")
import rc_bridge as r
w = r.MavV1Writer(255, 190)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for i in range(12):
    s.sendto(w.command_long(1, r.SOLO_COMPID, r.MAV_CMD_SOLO_NG, 1.0), ("127.0.0.1", 14560))
    time.sleep(0.2)
EOF
    sh $BASE/solo-ng-mode.sh stock; echo "  stock exit $?"
    k=$((k + 1))
done
wait_ready || { echo "STOP: Solo not back in Solo mode"; exit 1; }
echo "=== done $(date)"
