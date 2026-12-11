#!/bin/sh
# /opt/solo-openipc/test-rc-radio.sh - Phase 4 radio dry run on the stock 2.4 GHz card.
# Adds a temporary mon0 beside the SoloLink AP (like test-wfb-mon24.sh, so SSH
# stays up), runs start-rc.sh in radio mode on mon0 with the TEST keys, and checks
# that the uplink wfb_tx takes the bridge's RC overrides and injects them, and that
# the telemetry wfb_rx binds. One card can't hear its own injection, so the
# downlink receive itself is not tested here. Removes mon0 afterwards.

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
MON=mon0
TKEY=$BASE/keys/test/gs.key
[ -r $TKEY ] || { echo "no $TKEY (run test-wfb-mon24.sh once)"; exit 1; }

iw dev $MON info >/dev/null 2>&1 || {
    iw phy $WLAN_PHY interface add $MON type monitor || { echo "FAIL add $MON"; exit 1; }
}
ip link set $MON up
iw dev $MON info | grep -e type -e channel

: > $LOG_DIR/wfb_tx-mav.log
: > $LOG_DIR/wfb_rx-mav.log
RC_WLAN_IF=$MON RC_KEY=$TKEY $BASE/start-rc.sh
tail -n 6 $LOG_DIR/start-rc.log
sleep 8
echo "--- wfb_tx (uplink) log"
tail -n 6 $LOG_DIR/wfb_tx-mav.log
echo "--- wfb_rx (telemetry) log"
tail -n 4 $LOG_DIR/wfb_rx-mav.log
echo "--- processes"
ps | grep -e '[w]fb_' -e '[r]c_bridge'
echo "--- bridge status"
cat /var/run/solo-openipc-rc.status

$BASE/stop-rc.sh
iw dev $MON del && echo "removed $MON"
iw dev | grep -e Interface -e type
