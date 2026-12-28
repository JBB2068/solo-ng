#!/bin/sh
# /opt/solo-openipc/start-video.sh
# Solo-NG video receive: WFB-NG on 5.8 GHz -> 127.0.0.1:5600 -> i.MX6 VPU -> HDMI.
#
#   start-video.sh                 use settings from etc/openipc.conf
#   start-video.sh --revert 300    bench mode: restore the SoloLink AP after 300 s
#   start-video.sh --no-radio      only start the decoder (for test-video-clip.sh /
#                                  test-video-loopback.sh, or a stream sent over Wi-Fi)
#
# WARNING: with one Wi-Fi card, putting it in monitor mode takes down the
# SoloLink AP, so an SSH session over Wi-Fi drops. Run it detached, e.g.
#   nohup /opt/solo-openipc/start-video.sh --revert 300 >/dev/null 2>&1 &
# Undo with stop-video.sh. Touches no files outside /opt/solo-openipc and $LOG_DIR;
# stock services are only stopped, never edited.

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
. $BASE/lib.sh
# Camera mode: lib.sh camera_link has set the channel / width / link ID the camera is on.

RADIO=1
while [ $# -gt 0 ]; do
    case "$1" in
    --revert) REVERT_AFTER=$2; shift ;;
    --no-radio) RADIO=0 ;;
    *) echo "unknown option $1"; exit 1 ;;
    esac
    shift
done

mkdir -p $LOG_DIR
LOG=$LOG_DIR/start-video.log
exec >>$LOG 2>&1
echo "=== start-video $(date) radio=$RADIO channel=$CHANNEL revert=$REVERT_AFTER"

# Stop anything left from a previous run.
$BASE/stop-video.sh --keep-ap

# Solo-NG splash on the HDMI framebuffer. Video plays on an overlay above it,
# so the splash shows whenever no video is decoding. First save whatever the
# stock system left on fb0 (Open Solo's psplash "Please wait booting" image,
# not /3dr.fb.gz), so stop-video.sh can put exactly that back.
FBSAVE=/var/run/solo-openipc-fb0.gz
if [ -n "$SPLASH" ] && [ -r "$SPLASH" ] && [ "$(cat /sys/class/graphics/fb0/bits_per_pixel)" = 16 ]; then
    [ -s $FBSAVE ] || { cat /dev/fb0 | gzip -1 > $FBSAVE && echo "saved fb0 to $FBSAVE"; }
    zcat "$SPLASH" > /dev/fb0 && echo "splash $SPLASH"
fi

# 1. Stop stock Solo video (runlevel 4 only, but be safe) so UDP 5600 is free.
for p in video_recv.sh sn_decoder sn_master_rec; do
    killall $p 2>/dev/null && echo "stopped $p"
done

if [ $RADIO = 1 ]; then
    [ -r "$KEY" ] || { echo "missing key $KEY"; exit 1; }

    # 2. SoloLink AP off (single card), then the card into monitor mode.
    [ -x /etc/init.d/hostapd ] && /etc/init.d/hostapd stop
    killall hostapd 2>/dev/null
    for i in $(ls /sys/class/net); do
        [ "$i" = "$WLAN_IF" ] && continue
        [ -e /sys/class/net/$i/phy80211 ] && iw dev $i del && echo "removed $i"
    done
    ip link set $WLAN_IF down
    # On failure from here on, put the AP back: otherwise the controller is left
    # with no Wi-Fi and no revert timer (e.g. a 5 GHz CHANNEL on a 2.4 GHz-only card).
    iw dev $WLAN_IF set type monitor || { echo "monitor mode failed"; $BASE/stop-video.sh; exit 1; }
    ip link set $WLAN_IF up
    # Kernel 3.10 mac80211 silently ignores a request for the monitor channel it
    # used last time, even after the card was an AP on another channel: hop first.
    if [ "$CHANNEL" -le 14 ]; then HOP=1; [ "$CHANNEL" = 1 ] && HOP=6; else HOP=149; [ "$CHANNEL" = 149 ] && HOP=157; fi
    iw dev $WLAN_IF set channel $HOP HT20 2>/dev/null
    iw dev $WLAN_IF set channel $CHANNEL $BANDWIDTH || {
        echo "set channel $CHANNEL failed, restoring the AP"; $BASE/stop-video.sh; exit 1; }
    # Kernel 3.10 also injects at the lowest rate whatever wfb_tx asks for; a
    # legacy rate mask raises it (stop-video.sh clears it).
    if [ -n "$INJECT_RATE" ]; then
        if [ "$CHANNEL" -le 14 ]; then RB=legacy-2.4; else RB=legacy-5; fi
        iw dev $WLAN_IF set bitrates $RB $INJECT_RATE && echo "injection rate $INJECT_RATE Mbps"
    fi
    iw dev $WLAN_IF info

    # Stock /etc/network/interfaces adds "iptables -t nat -A POSTROUTING -j MASQUERADE".
    # With wlan0-ap (10.1.1.1) gone, that rule makes every new loopback UDP flow fail
    # (sendto EPERM), so wfb_rx output never reaches the decoder, RC bridge or OSD.
    # Exempt loopback (runtime only, removed by stop-video.sh). Delete first so
    # repeated starts keep a single copy.
    if command -v iptables >/dev/null; then
        iptables -t nat -D POSTROUTING -o lo -j RETURN 2>/dev/null
        iptables -t nat -I POSTROUTING 1 -o lo -j RETURN && echo "nat: loopback exempt from MASQUERADE"
    fi

    # 3. wfb_rx: decrypt video radio port -> 127.0.0.1:$VIDEO_PORT
    #    run_logged (lib.sh): log through a pipe, so a busy flash never holds wfb_rx.
    run_logged /var/run/solo-openipc-wfb_rx.pid $LOG_DIR/wfb_rx-video.log \
        $BASE/bin/wfb_rx -K $KEY -i $LINK_ID -p $VIDEO_RADIO_PORT -R $PCAP_RCVBUF \
        -c 127.0.0.1 -u $VIDEO_PORT -l 1000 $WLAN_IF
    echo "wfb_rx pid $RUN_PID"
fi

# 4. Hardware decode to HDMI. No h264parse in GStreamer 0.10 here; vpudec takes
#    the depayloaded byte-stream directly. Raise rmem_max (runtime only) so
#    udpsrc can get a bigger socket buffer.
if [ "$(cat /proc/sys/net/core/rmem_max)" -lt $UDP_RCVBUF ]; then
    echo $UDP_RCVBUF > /proc/sys/net/core/rmem_max
fi
RTPCAPS='application/x-rtp,media=(string)video,clock-rate=(int)90000,encoding-name=(string)H264,payload=(int)96'
touch /var/run/solo-openipc-video.run
(
    # Restart the decoder if it exits (vpudec stops on a corrupt stream).
    while [ -e /var/run/solo-openipc-video.run ]; do
        gst-launch-0.10 udpsrc port=$VIDEO_PORT buffer-size=$UDP_RCVBUF caps="$RTPCAPS" \
            ! tee name=t \
            t. ! rtph264depay ! vpudec $VPUDEC_OPTS ! ${VIDEO_SINK:-mfw_v4lsink} $SINK_OPTS \
            t. ! queue leaky=downstream max-size-buffers=10 ! udpsink host=127.0.0.1 port=${DVR_PORT:-5602} sync=false async=false \
            >>$LOG_DIR/gst-video.log 2>&1
        [ -e /var/run/solo-openipc-video.run ] && { echo "decoder exited, restarting"; vpu_unlock 2; sleep 1; }
    done
) &
echo $! > /var/run/solo-openipc-gst.pid
echo "decoder loop pid $!"

# GStreamer 0.10 rtph264depay + vpudec can freeze on the old frame if the camera
# reboots (new RTP SSRC/timestamps). Restart gst-launch-0.10 whenever wfb_rx-video.log
# transitions from 0 packets for >=2 s back to >0 packets.
(
    had_gap=0
    zero_streak=0
    while [ -e /var/run/solo-openipc-video.run ]; do
        sleep 1
        # Only the end: the log grows to many MB, and reading it all took 1.6 s of CPU each time.
        pkts=$(tail -c 4096 $LOG_DIR/wfb_rx-video.log 2>/dev/null | grep '	PKT	' | tail -n 1 | awk -F'\t' '{split($3,a,":"); print a[1]}')
        [ -n "$pkts" ] || continue
        if [ "$pkts" -eq 0 ] 2>/dev/null; then
            zero_streak=$((zero_streak + 1))
            [ "$zero_streak" -ge 2 ] && had_gap=1
        else
            if [ "$had_gap" = 1 ]; then
                echo "video returned after gap, restarting decoder" >>$LOG
                killall gst-launch-0.10 2>/dev/null
            fi
            had_gap=0
            zero_streak=0
        fi
    done
) &
echo $! > /var/run/solo-openipc-gstwatch.pid

# 5. HDMI OSD on fb0 (blended over the video by the IPU, not the VPU/CPU path).
#    OSD_STYLE=panels: bin/hdmi_osd (SoloWebUtility2's overlay + Solo-NG panels),
#    logs to syslog as hdmi_osd. classic: bin/osd.py. Both read the OSD_* look
#    from openipc.conf while running.
OSDPID=
if [ "${OSD:-0}" = 1 ]; then
    if [ "${OSD_STYLE:-panels}" != classic ] && [ -x $BASE/bin/hdmi_osd ]; then
        SPLASH_RAW=/var/run/solo-openipc-splash.raw
        [ -s $SPLASH_RAW ] || zcat $BASE/share/solo-ng.fb.gz > $SPLASH_RAW 2>/dev/null || rm -f $SPLASH_RAW
        $BASE/bin/hdmi_osd --fb /dev/fb0 --alpha key --sniff-port 0 --extras-port ${OSD_EXTRAS_PORT:-14591} \
            --udp ${OSD_PORT:-14650} --settings $BASE/etc/openipc.conf \
            --wfb-log $LOG_DIR/wfb_rx-video.log --splash $SPLASH_RAW \
            --disable-file /var/run/solo-openipc-osd.disable >>$LOG_DIR/osd.log 2>&1 &
        OSDPID=$!
    elif [ -r $BASE/bin/osd.py ]; then
        python $BASE/bin/osd.py >>$LOG_DIR/osd.log 2>&1 &
        OSDPID=$!
    fi
    [ -n "$OSDPID" ] && { echo $OSDPID > /var/run/solo-openipc-osd.pid; echo "osd pid $OSDPID"; }
fi

# Bench safety net.
if [ "$REVERT_AFTER" -gt 0 ] 2>/dev/null; then
    ( sleep $REVERT_AFTER; echo "revert timer fired"; $BASE/stop-video.sh ) &
    echo $! > /var/run/solo-openipc-revert.pid
fi
echo "started"
