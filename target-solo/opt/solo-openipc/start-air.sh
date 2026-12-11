#!/bin/sh
# /opt/solo-openipc/start-air.sh   (3DR Solo drone, Open Solo 4)
# Switch the Solo from the stock SoloLink Wi-Fi link to WFB-NG:
#   video    HDMI in -> VPU H.264 -> RTP -> wfb_tx (radio port 0)
#   telem    Pixhawk ttymxc1 -> mav_serial.py -> wfb_tx (radio port 16)
#   sticks   wfb_rx (radio port 144) -> mav_serial.py -> stock pixrc -> Pixhawk RC in
#
#   start-air.sh                 use etc/air.conf
#   start-air.sh --revert 300    bench mode: go back to stock SoloLink after 300 s
#                                (skipped, and retried every 10 s, while armed)
#   start-air.sh --no-video      telemetry and sticks only
#   start-air.sh --check         only the safety check below; exit 0 = disarmed
#                                (bin/air_ctl.py asks this before agreeing to switch)
#
# Refuses to start unless the flight controller reports DISARMED, because the
# switch drops the stock stick link for a few seconds.
#
# The Wi-Fi card goes into monitor mode, so the SoloLink connection (and SSH to
# 10.1.1.10) drops. Run it detached:
#   nohup /opt/solo-openipc/start-air.sh --revert 300 >/dev/null 2>&1 &
# Undo with stop-air.sh, or reboot. Runtime changes only: nothing under /etc or
# /usr is edited. Stock services are stopped by "init 3" (the stock not-paired
# runlevel) and pair_solo.py is paused with SIGSTOP; stop-air.sh restores both.

BASE=/opt/solo-openipc
. $BASE/etc/air.conf
. $BASE/lib-air.sh

REVERT_AFTER=0
CHECK_ONLY=0
while [ $# -gt 0 ]; do
    case "$1" in
    --revert) REVERT_AFTER=$2; shift ;;
    --no-video) VIDEO=0 ;;
    --check) CHECK_ONLY=1 ;;
    *) echo "unknown option $1"; exit 1 ;;
    esac
    shift
done

mkdir -p $LOG_DIR
LOG=$LOG_DIR/start-air.log
exec >>$LOG 2>&1
echo "=== start-air $(date) channel=$CHANNEL video=$VIDEO rc_out=$RC_OUT revert=$REVERT_AFTER"

[ -e $AIR_RUN ] && { echo "already running (stop-air.sh first)"; exit 1; }
[ -r "$KEY" ] || { echo "missing key $KEY"; exit 1; }
for b in wfb_tx wfb_rx; do [ -x $BASE/bin/$b ] || { echo "missing $BASE/bin/$b"; exit 1; }; done

# 1. Safety: the FC must say disarmed. telem_forwarder owns the serial port in
#    runlevel 4, so pause it while we listen (telemetry only; sticks go via pixrc).
TELEM=$(pids_of telem_forwarder)
[ -n "$TELEM" ] && kill -STOP $TELEM
rm -f $AIR_STATUS
ARMED=$(python $BASE/bin/mav_serial.py --check-armed 5)
RC=$?
[ -n "$TELEM" ] && kill -CONT $TELEM
echo "flight controller: $ARMED"
if [ $RC != 0 ]; then
    echo "REFUSED: flight controller is not reporting disarmed ($ARMED)"
    exit 1
fi
[ $CHECK_ONLY = 1 ] && { echo "check only: disarmed"; exit 0; }

# 2. Stop the stock flight services (pixrc, telem_forwarder, vidlaunch,
#    shotmanager...): runlevel 3 is the stock "not paired" level.
RL=$(runlevel | awk '{print $2}')
echo "$RL" > $PIDDIR/solo-openipc-runlevel
if [ "$RL" = 4 ]; then
    # Stock video first, cleanly (bin/vid_stop.py says why). VID = the new vidlaunch
    # that init started, frozen before it opens the camera.
    VID=$(python $BASE/bin/vid_stop.py) && echo "stock video stopped cleanly" || VID=
    init 3
    # Once init's SIGTERM waits for it, let it go: it exits at once. (Otherwise init
    # kills it after 5 s.)
    if [ -n "$VID" ]; then
        for i in 1 2 3; do
            grep -q '^ShdPnd:.*[1-9a-f]' /proc/$VID/status 2>/dev/null && { kill -CONT $VID; break; }
            sleep 1
        done
    fi
    for i in 1 2 3 4 5 6 7 8 9 10; do
        [ -z "$(pids_of pixrc)$(pids_of vidlaunch)$(pids_of telem_forwarder)" ] && break
        sleep 1
    done
fi
echo "runlevel $(runlevel)"

# 3. Pause the pairing daemon (init would respawn it if killed) and drop the
#    station link. Remember wpa_supplicant's command line for stop-air.sh.
for p in $(pids_of_py pair_solo.py); do kill -STOP $p && echo $p >> $PIDDIR/solo-openipc-pair.stopped; done
WPA=$(pids_of wpa_supplicant)
if [ -n "$WPA" ]; then
    tr '\0' ' ' < /proc/$WPA/cmdline > $PIDDIR/solo-openipc-wpa.cmd
    kill $WPA
    for i in 1 2 3 4 5; do kill -0 $WPA 2>/dev/null || break; sleep 1; done
fi
killall udhcpc 2>/dev/null

rm -f $AIR_STOPPED
touch $AIR_RUN

# 4. Card into monitor mode on the WFB-NG channel.
# "Device or resource busy" right after wpa_supplicant exits: retry.
ok=0
for i in 1 2 3 4 5; do
    ip link set $WLAN_IF down
    iw dev $WLAN_IF set type monitor && { ok=1; break; }
    sleep 1
done
[ $ok = 1 ] || { echo "monitor mode failed"; $BASE/stop-air.sh; exit 1; }
# Kernel 3.10 mac80211 remembers the last monitor channel and silently ignores
# a request for the same one, even after the card was back in managed mode on
# another channel (it then stays there, "no HT", and injection crawls). So hop
# to a different channel first, then to CHANNEL, and check it took.
if [ "$CHANNEL" -le 14 ]; then HOP=1; [ "$CHANNEL" = 1 ] && HOP=6; else HOP=149; [ "$CHANNEL" = 149 ] && HOP=157; fi
ok=0
for i in 1 2 3 4 5; do
    ip link set $WLAN_IF up && iw dev $WLAN_IF set channel $HOP HT20 && iw dev $WLAN_IF set channel $CHANNEL $BANDWIDTH \
        && iw dev $WLAN_IF info | grep -q "channel $CHANNEL (.*width: 20 MHz," && { ok=1; break; }
    echo "channel not set yet, retrying"
    sleep 1
done
if [ $ok != 1 ]; then
    echo "set channel $CHANNEL $BANDWIDTH failed"
    iw dev; ip link; for d in /proc/[0-9]*; do echo "${d#/proc/} $(cat $d/comm)"; done
    $BASE/stop-air.sh; exit 1
fi
[ -n "$TXPOWER_MBM" ] && iw dev $WLAN_IF set txpower fixed $TXPOWER_MBM
# Kernel 3.10 ignores wfb_tx's radiotap MCS and sends injected frames at the
# lowest rate (1 Mbps on 2.4 GHz: ~85 packets/s, video drops). A legacy rate
# mask on the interface raises it; stop-air.sh clears it again.
if [ -n "$INJECT_RATE" ]; then
    if [ "$CHANNEL" -le 14 ]; then RB=legacy-2.4; else RB=legacy-5; fi
    iw dev $WLAN_IF set bitrates $RB $INJECT_RATE && echo "injection rate $INJECT_RATE Mbps"
fi
iw dev $WLAN_IF info

# 5. Radio. -Q: kernel 3.10 has no PACKET_QDISC_BYPASS.
keep_running wfb_rx-mav $BASE/bin/wfb_rx -K $KEY -i $LINK_ID -p $MAV_RX_RADIO_PORT \
    -c 127.0.0.1 -u $MAV_UPLINK_OUT -l 1000 $WLAN_IF
keep_running wfb_tx-mav $BASE/bin/wfb_tx -Q -K $KEY -i $LINK_ID -p $MAV_TX_RADIO_PORT \
    -u $MAV_DOWNLINK_IN -k $MAV_FEC_K -n $MAV_FEC_N -M $MAV_MCS -B $MAV_BW -G long -l 1000 $WLAN_IF

# 6. Sticks and telemetry.
if [ "$RC_OUT" = pixrc ]; then
    keep_running pixrc /usr/bin/pixrc
fi
keep_running mav_serial python $BASE/bin/mav_serial.py

# 7. Video.
if [ "$VIDEO" = 1 ]; then
    # Optional IPU scaling (VIDEO_OUT_WIDTH/HEIGHT), caps AFTER mfw_ipucsc as in the
    # stock vidlaunch; without it the encoder gets the capture size. No spaces allowed.
    SCALE_STEP=identity
    [ -n "$VIDEO_OUT_WIDTH" ] && [ -n "$VIDEO_OUT_HEIGHT" ] && \
        SCALE_STEP="video/x-raw-yuv,format=(fourcc)I420,width=$VIDEO_OUT_WIDTH,height=$VIDEO_OUT_HEIGHT"
    # wfb_tx's UDP input buffer must ride out injection stalls (bench 2026-12-04:
    # up to 311 ms when the channel is busy). The kernel default (160 KB) overflowed
    # and dropped bursts of up to 100 packets: the pixelation. rmem_max caps -R, so
    # raise it while in Solo-NG; stop-air.sh puts the old value back.
    RCVBUF=0
    if [ "${VIDEO_TX_RCVBUF:-0}" -gt 0 ] 2>/dev/null; then
        RCVBUF=$VIDEO_TX_RCVBUF
        old=$(cat /proc/sys/net/core/rmem_max)
        if [ "$old" -lt "$RCVBUF" ]; then
            [ -e $PIDDIR/solo-openipc-rmem_max ] || echo $old > $PIDDIR/solo-openipc-rmem_max
            echo $RCVBUF > /proc/sys/net/core/rmem_max && echo "rmem_max $old -> $RCVBUF"
        fi
    fi
    keep_running wfb_tx-video $BASE/bin/wfb_tx -Q -K $KEY -i $LINK_ID -p $VIDEO_RADIO_PORT \
        -u $VIDEO_UDP_PORT -R $RCVBUF -k $VIDEO_FEC_K -n $VIDEO_FEC_N -M $VIDEO_MCS -B 20 -G long -l 1000 \
        -C ${VIDEO_CTL_PORT:-0} $WLAN_IF
    # Backlog in that buffer, per second (log udpq-video.log): sizes VIDEO_TX_RCVBUF.
    [ "${VIDEO_QUEUE_LOG:-0}" = 1 ] && keep_running udpq-video python $BASE/bin/udpq_log.py $VIDEO_UDP_PORT
    keep_running gst-video gst-launch-0.10 mfw_v4lsrc fps-n=$VIDEO_FPS queue-size=${VIDEO_QUEUE:-6} \
        ! "video/x-raw-yuv,width=$VIDEO_WIDTH,height=$VIDEO_HEIGHT" \
        ! mfw_ipucsc \
        ! $SCALE_STEP \
        ! vpuenc codec=6 bitrate=$VIDEO_BITRATE gopsize=$VIDEO_GOP framerate-nu=$VIDEO_FPS force-framerate=true seqheader-method=3 \
        ! rtph264pay pt=96 mtu=1400 config-interval=1 \
        ! udpsink host=127.0.0.1 port=$VIDEO_UDP_PORT sync=false async=false
fi

# 8. Bench safety net: back to stock after REVERT_AFTER s, never while armed.
if [ "$REVERT_AFTER" -gt 0 ] 2>/dev/null; then
    (
        sleep $REVERT_AFTER
        echo "revert timer fired"
        # Retry until stop-air.sh has finished (it writes AIR_STOPPED last). It
        # refuses while armed; once a run crashed part-way (BusyBox sh segfault,
        # bench 2026-12-03) after AIR_RUN was gone, so AIR_RUN is not the test.
        while [ ! -e $AIR_STOPPED ]; do $BASE/stop-air.sh || sleep 10; done
    ) &
    echo $! > $PIDDIR/solo-openipc-revert.pid
fi
echo "started"
