#!/bin/sh
# /opt/solo-openipc/stop-rc.sh
# Undo start-rc.sh.
#
#   stop-rc.sh                   stop bridge + mav wfb_tx/wfb_rx, remove the DNAT
#                                rule and /var/run/solo.ip (if it is ours)
#   stop-rc.sh --restart-stm32   also restart the stock stm32 daemon, so it forgets
#                                127.0.0.1 and pairs with a real Solo again without
#                                a reboot (use when going back to stock mode)
#   stop-rc.sh --radio-only      stop only the mav wfb_tx/wfb_rx (settings-mode.sh)
#   stop-rc.sh --keep-redirect   (internal, used by start-rc.sh)

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf

KEEP=0
RESTART_STM32=0
TUN_PIDS="wfb_tun wfb_tx-tun wfb_rx-tun"   # the camera IP tunnel (start-rc.sh start_tunnel)

# The stock transmit queue length, saved by start-rc.sh (UPLINK_TXQLEN).
restore_txqlen() {
    f=/var/run/solo-openipc-txqlen
    [ -s $f ] && cat $f > /sys/class/net/$WLAN_IF/tx_queue_len 2>/dev/null
    rm -f $f
    f=/var/run/solo-openipc-hwqlen      # "ath9k-dir bk be vi vo" (UPLINK_HWQLEN)
    if [ -s $f ]; then
        set -- $(cat $f)
        echo $2 > $1/qlen_bk; echo $3 > $1/qlen_be; echo $4 > $1/qlen_vi; echo $5 > $1/qlen_vo
    fi
    rm -f $f
}

for a in "$@"; do
    case "$a" in
    --radio-only)
        # just the radio side (settings-mode.sh); the bridge keeps running
        for f in wfb_tx-mav wfb_rx-mav $TUN_PIDS; do
            p=/var/run/solo-openipc-$f.pid
            [ -s $p ] && kill $(cat $p) 2>/dev/null
            rm -f $p
        done
        restore_txqlen
        exit 0 ;;
    --keep-redirect) KEEP=1 ;;
    --restart-stm32) RESTART_STM32=1 ;;
    esac
done

rm -f /var/run/solo-openipc-rc.run
for f in rc rctx menu fec wfb_tx-mav wfb_rx-mav $TUN_PIDS; do
    p=/var/run/solo-openipc-$f.pid
    [ -s $p ] && kill $(cat $p) 2>/dev/null
    rm -f $p
done
# the python child of the restart loop
for p in $(ps | grep '[r]c_bridge.py' | awk '{print $1}'); do kill $p; done
killall rc_tx 2>/dev/null
rm -f /var/run/solo-openipc-rctx.run
for p in $(ps | grep '[m]enu.py' | awk '{print $1}'); do kill $p; done
for p in $(ps | grep '[f]ec_ctl.py' | awk '{print $1}'); do kill $p; done
rm -f /var/run/solo-openipc-fec

[ $KEEP = 1 ] && exit 0
restore_txqlen

DNAT="-o lo -p udp -d 127.0.0.1 --dport 5005 -j DNAT --to-destination 127.0.0.1:$RC_IN_PORT"
while iptables -t nat -C OUTPUT $DNAT 2>/dev/null; do
    iptables -t nat -D OUTPUT $DNAT
done

SOLO_IP_FILE=/var/run/solo.ip
if [ "$(cat $SOLO_IP_FILE 2>/dev/null)" = "127.0.0.1" ]; then
    rm -f $SOLO_IP_FILE
    [ -s $SOLO_IP_FILE.solo-openipc.bak ] && mv $SOLO_IP_FILE.solo-openipc.bak $SOLO_IP_FILE
fi
if [ $RESTART_STM32 = 1 ]; then
    killall stm32 && echo "stm32 restarted (init respawns it)"
fi
rm -f /var/run/solo-openipc-rc.status
echo "rc stopped"
