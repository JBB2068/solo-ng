#!/bin/sh
# /opt/solo-openipc/start-rc.sh
# Phase 4: Artoo sticks -> MAVLink RC_CHANNELS_OVERRIDE uplink, and downlink
# telemetry -> the controller screen. See bin/rc_bridge.py.
#
#   start-rc.sh                  bridge + wfb_tx (uplink) + wfb_rx (telemetry).
#                                Needs $WLAN_IF already in monitor mode
#                                (start-video.sh does that).
#   start-rc.sh --no-radio       bridge only (bench test: overrides go to
#                                127.0.0.1:$MAV_UPLINK_PORT, nothing is sent over the air)
#   start-rc.sh --radio-only     only (re)start the radio wfb_tx/wfb_rx; leave the
#                                running bridge alone (settings-mode.sh)
#   start-rc.sh --restart-stm32  also restart the stock stm32 daemon if it already
#                                latched a real Solo IP (see below)
#
# How the stick data is obtained without touching /dev/ttymxc1: the stock stm32
# daemon sends 26-byte RC frames to the IP in /var/run/solo.ip, UDP 5005. It
# polls that file once a second until it exists, then keeps the IP until it
# restarts. We write 127.0.0.1 there (tmpfs, runtime only) and add an iptables
# OUTPUT DNAT rule 127.0.0.1:5005 -> 127.0.0.1:$RC_IN_PORT (runtime only), because
# stm32 itself listens on *:5005. Nothing under /etc is edited.

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
. $BASE/lib.sh
# Bench overrides (a temporary mon0 and test keys, for bench tests).
WLAN_IF=${RC_WLAN_IF:-$WLAN_IF}
KEY=${RC_KEY:-$KEY}

RADIO=1
RADIO_ONLY=0
RESTART_STM32=0
while [ $# -gt 0 ]; do
    case "$1" in
    --no-radio) RADIO=0 ;;
    --radio-only) RADIO_ONLY=1 ;;
    --restart-stm32) RESTART_STM32=1 ;;
    *) echo "unknown option $1"; exit 1 ;;
    esac
    shift
done

mkdir -p $LOG_DIR
LOG=$LOG_DIR/start-rc.log
exec >>$LOG 2>&1
echo "=== start-rc $(date) radio=$RADIO radio_only=$RADIO_ONLY"

if [ $RADIO_ONLY = 1 ]; then
    $BASE/stop-rc.sh --radio-only
else
    $BASE/stop-rc.sh --keep-redirect
fi

start_radio() {
    [ -r "$KEY" ] || { echo "missing key $KEY"; return 1; }
    iw dev $WLAN_IF info | grep -q "type monitor" || {
        echo "$WLAN_IF is not in monitor mode (run start-video.sh first)"; return 1; }
    # Short transmit queue. The controller only transmits the uplink (sticks,
    # heartbeats, commands), but the stock queue holds 1000 packets: whenever the
    # radio drains a little slower than the sticks arrive (busy channel, 1 Mbps
    # injection), it fills and every stick packet waits seconds behind old ones.
    # With a few packets wfb_tx gets ENOBUFS instead and the stale packet is dropped.
    # Restored by stop-rc.sh.
    UPLINK_TXQLEN=${UPLINK_TXQLEN-8}     # also on devices whose openipc.conf predates it
    if [ "$UPLINK_TXQLEN" -gt 0 ] 2>/dev/null; then
        q=/sys/class/net/$WLAN_IF/tx_queue_len
        [ -s /var/run/solo-openipc-txqlen ] || cat $q > /var/run/solo-openipc-txqlen
        echo $UPLINK_TXQLEN > $q && echo "$WLAN_IF tx queue $(cat /var/run/solo-openipc-txqlen) -> $UPLINK_TXQLEN packets"
    fi
    # Below that queue ath9k keeps up to 123 frames per access class in the card.
    # Flight 2026-12-12: the uplink wfb_tx's sendmsg blocked up to 2.1 s for 35 s
    # after takeoff (radio draining slower than the sticks), i.e. that whole
    # chain was full. Cap the card's queues too; restored by stop-rc.sh.
    UPLINK_HWQLEN=${UPLINK_HWQLEN-4}
    ATH=$(ls -d /sys/kernel/debug/ieee80211/phy*/ath9k 2>/dev/null | head -n 1)
    if [ "$UPLINK_HWQLEN" -gt 0 ] 2>/dev/null && [ -n "$ATH" ] && [ -w $ATH/qlen_be ]; then
        [ -s /var/run/solo-openipc-hwqlen ] || \
            echo "$ATH $(cat $ATH/qlen_bk) $(cat $ATH/qlen_be) $(cat $ATH/qlen_vi) $(cat $ATH/qlen_vo)" \
                > /var/run/solo-openipc-hwqlen
        for ac in bk be vi vo; do echo $UPLINK_HWQLEN > $ATH/qlen_$ac; done
        echo "ath9k card queues -> $UPLINK_HWQLEN frames ($ATH)"
    fi
    # -Q: kernel 3.10 has no PACKET_QDISC_BYPASS. Above video / OSD / DVR priority.
    # run_logged (lib.sh): the log goes through a pipe, so a busy flash never holds wfb_tx.
    run_logged /var/run/solo-openipc-wfb_tx-mav.pid $LOG_DIR/wfb_tx-mav.log \
        nice -n ${RC_NICE_LEVEL:--10} $BASE/bin/wfb_tx -Q -K $KEY -i $LINK_ID -p $MAV_TX_RADIO_PORT -u $MAV_UPLINK_PORT \
        -k $MAV_FEC_K -n $MAV_FEC_N -M $MAV_MCS -B $MAV_BW -G long -l 1000 $WLAN_IF
    echo "wfb_tx mav pid $RUN_PID"
    run_logged /var/run/solo-openipc-wfb_rx-mav.pid $LOG_DIR/wfb_rx-mav.log \
        $BASE/bin/wfb_rx -K $KEY -i $LINK_ID -p $MAV_RX_RADIO_PORT \
        -c 127.0.0.1 -u $MAV_DOWNLINK_PORT -l 1000 $WLAN_IF
    echo "wfb_rx mav pid $RUN_PID"
    # OpenIPC camera: its IP tunnel (camera 10.5.0.10), for SSH / web to the camera.
    # Best effort: the sticks never depend on it.
    if [ -e $CAMERA_FLAG ] && [ "${TUNNEL:-0}" = 1 ]; then
        if start_tunnel; then
            # Saved channel / width / link ID differ from the camera's: move the camera
            # over the tunnel, then this radio (bin/camera.py --sync; never while armed).
            nohup python $BASE/bin/camera.py --sync >>$LOG_DIR/camera-link.log 2>&1 </dev/null &
        else
            echo "tunnel not started (video and sticks unaffected)"
        fi
    fi
}

start_tunnel() {
    # tun.ko is built for this kernel by build/build-tun.sh (stock kernel has no TUN).
    if [ ! -e /sys/module/tun ]; then
        [ -r $BASE/lib/tun.ko ] || { echo "no $BASE/lib/tun.ko"; return 1; }
        insmod $BASE/lib/tun.ko || return 1
        echo "tun.ko loaded"
    fi
    if [ ! -c /dev/net/tun ]; then
        mkdir -p /dev/net
        mknod /dev/net/tun c 10 200 || return 1
    fi
    [ -x $BASE/bin/wfb_tun ] || { echo "no $BASE/bin/wfb_tun"; return 1; }
    run_logged /var/run/solo-openipc-wfb_tx-tun.pid $LOG_DIR/wfb_tx-tun.log \
        $BASE/bin/wfb_tx -Q -K $KEY -i $LINK_ID -p $TUN_TX_RADIO_PORT -u $TUN_UDP_OUT \
        -k $MAV_FEC_K -n $MAV_FEC_N -M $MAV_MCS -B $MAV_BW -G long -l 1000 $WLAN_IF
    run_logged /var/run/solo-openipc-wfb_rx-tun.pid $LOG_DIR/wfb_rx-tun.log \
        $BASE/bin/wfb_rx -K $KEY -i $LINK_ID -p $TUN_RX_RADIO_PORT \
        -c 127.0.0.1 -u $TUN_UDP_IN -l 1000 $WLAN_IF
    run_logged /var/run/solo-openipc-wfb_tun.pid $LOG_DIR/wfb_tun.log \
        $BASE/bin/wfb_tun -a $TUN_ADDR -c 127.0.0.1 -u $TUN_UDP_OUT -l $TUN_UDP_IN
    echo "tunnel $TUN_ADDR pid $RUN_PID (radio ports tx $TUN_TX_RADIO_PORT, rx $TUN_RX_RADIO_PORT)"
}

if [ $RADIO_ONLY = 1 ]; then
    start_radio || exit 1
    echo "radio started"
    exit 0
fi

# 0. Give this controller its own MAVLink component ID (once, saved in openipc.conf).
#    The camera's rc_lock (docs/air-unit-settings.md, "One controller at a time") tells
#    controllers apart by it: every controller's packets reach the camera from the same
#    address, so the shared default 190 would make two controllers look like one.
#    200-249, from the last two bytes of the Wi-Fi MAC (plain shell: the controller's
#    BusyBox has no cksum). ArduPilot only checks the sysid (SYSID_MYGCS), so any compid
#    works for the sticks. Written only when the result is valid, so a missing MAC can
#    never leave an empty GCS_COMPID (rc_bridge would fail on it).
if [ "$GCS_COMPID" = 190 ]; then
    mac=$(cat /sys/class/net/$WLAN_IF/address 2>/dev/null || cat /sys/class/net/wlan0/address 2>/dev/null)
    tail=${mac#??:??:??:??:}
    hex=${tail%%:*}${tail##*:}
    case "$hex" in
    [0-9a-fA-F][0-9a-fA-F][0-9a-fA-F][0-9a-fA-F])
        new=$(( 200 + 0x$hex % 50 ))
        if [ "$new" -ge 200 ] 2>/dev/null && [ "$new" -le 249 ]; then
            sed -i -e "s/^GCS_COMPID=190\([^0-9]\)/GCS_COMPID=$new\1/" \
                -e "s/^GCS_COMPID=190\$/GCS_COMPID=$new/" $BASE/etc/openipc.conf
            echo "GCS_COMPID 190 -> $new (from $mac)"
            GCS_COMPID=$new
        fi ;;
    *) echo "GCS_COMPID stays 190 (no usable Wi-Fi MAC: '$mac')" ;;
    esac
fi

# 1. Redirect stm32's RC frames to the bridge.
DNAT="-o lo -p udp -d 127.0.0.1 --dport 5005 -j DNAT --to-destination 127.0.0.1:$RC_IN_PORT"
iptables -t nat -C OUTPUT $DNAT 2>/dev/null || iptables -t nat -I OUTPUT $DNAT || {
    echo "iptables DNAT failed"; exit 1; }

SOLO_IP_FILE=/var/run/solo.ip
if [ -s $SOLO_IP_FILE ] && [ "$(cat $SOLO_IP_FILE)" != "127.0.0.1" ]; then
    echo "stm32 already sends RC to $(cat $SOLO_IP_FILE)"
    if [ $RESTART_STM32 = 1 ]; then
        cp $SOLO_IP_FILE $SOLO_IP_FILE.solo-openipc.bak
        echo 127.0.0.1 > $SOLO_IP_FILE
        killall stm32 && echo "stm32 restarted (init respawns it)"
    else
        echo "re-run with --restart-stm32 to take over RC (or reboot)"; exit 1
    fi
else
    echo 127.0.0.1 > $SOLO_IP_FILE
fi

# 2. Radio: uplink (GS -> drone) and telemetry downlink (drone -> GS).
if [ $RADIO = 1 ]; then
    start_radio || exit 1
fi

# 3. The bridge, restarted if it dies.
touch /var/run/solo-openipc-rc.run
# 3a. The sticks themselves: bin/rc_tx (C, real-time priority, never touches storage;
#     build/rc_tx) when RC_SENDER=c. It owns RC_IN_PORT, sends the overrides and passes
#     each stick frame to rc_bridge.py on RC_FWD_PORT; the bridge sends it the channel plan
#     on RC_CTL_PORT. RC_SENDER=python: the bridge sends them itself, as before 2026-12-18.
rm -f /var/run/solo-openipc-rctx.run
if [ "${RC_SENDER:-c}" = c ] && [ -x $BASE/bin/rc_tx ]; then
    touch /var/run/solo-openipc-rctx.run
    (
        while [ -e /var/run/solo-openipc-rc.run ]; do
            $BASE/bin/rc_tx --in $RC_IN_PORT --out $MAV_UPLINK_PORT --fwd ${RC_FWD_PORT:-15007} \
                --ctl ${RC_CTL_PORT:-15008} --prio ${RC_TX_PRIO:-40} >>$LOG_DIR/rc_tx.log 2>&1
            [ -e /var/run/solo-openipc-rc.run ] && { echo "rc_tx exited, restarting"; usleep 200000; }
        done
    ) &
    echo $! > /var/run/solo-openipc-rctx.pid
    echo "rc_tx loop pid $!"
fi

(
    while [ -e /var/run/solo-openipc-rc.run ]; do
        nice -n ${RC_NICE_LEVEL:--10} python $BASE/bin/rc_bridge.py >>$LOG_DIR/rc_bridge.log 2>&1
        [ -e /var/run/solo-openipc-rc.run ] && { echo "rc_bridge exited, restarting"; sleep 1; }
    done
) &
echo $! > /var/run/solo-openipc-rc.pid
echo "rc_bridge loop pid $!"

# 4. HDMI settings menu (bin/menu.py, docs/hdmi-menu.md): Preset 1 long hold
#    while disarmed. The bridge opens and closes it; hdmi_osd draws it. Restarted if it dies.
if [ "${MENU:-1}" = 1 ] && [ -r $BASE/bin/menu.py ]; then
    (
        while [ -e /var/run/solo-openipc-rc.run ]; do
            nice -n 5 python $BASE/bin/menu.py >>$LOG_DIR/menu.log 2>&1
            [ -e /var/run/solo-openipc-rc.run ] && { echo "menu.py exited, restarting"; sleep 2; }
        done
    ) &
    echo $! > /var/run/solo-openipc-menu.pid
    echo "menu loop pid $!"
fi
# 5. Video FEC for the OpenIPC camera (bin/fec_ctl.py, docs/video-fec.md): adaptive or fixed,
#    sent to the camera over the tunnel. Low priority; the sticks never depend on it.
if [ -e $CAMERA_FLAG ] && [ "${TUNNEL:-0}" = 1 ] && [ -r $BASE/bin/fec_ctl.py ]; then
    (
        while [ -e /var/run/solo-openipc-rc.run ]; do
            nice -n 5 python $BASE/bin/fec_ctl.py >>$LOG_DIR/fec_ctl.log 2>&1
            [ -e /var/run/solo-openipc-rc.run ] && { echo "fec_ctl.py exited, restarting"; sleep 2; }
        done
    ) &
    echo $! > /var/run/solo-openipc-fec.pid
    echo "fec_ctl loop pid $!"
fi
echo "started"
