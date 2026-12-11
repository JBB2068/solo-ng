#!/bin/sh
# Phase 3 bench test, decoder-only: replay a pre-encoded H.264 clip as RTP to
# 127.0.0.1:5600 at real-time pace, so the VPU only decodes during the test
# (test-video-loopback.sh encodes and decodes at once, which halves 1080p).
#
#   sh test-video-clip.sh make W H FPS SECS BITRATE   # encode clip (offline, VPU)
#   sh test-video-clip.sh send W H FPS                # send clip as RTP to :5600
#   sh test-video-clip.sh test W H FPS                # start receiver + send, report fps
#
# Clips live in /log/solo-openipc-test-WxH-FPS.mp4 (/log has GBs free).

MODE=$1
W=${2:-1920}
H=${3:-1080}
FPS=${4:-30}
SECS=${5:-20}
BR=${6:-8000000}
PORT=5600
PATTERN=${PATTERN:-ball}   # PATTERN=snow gives an incompressible, high-bitrate clip
CLIP=/log/solo-openipc-test-${W}x${H}-${FPS}-${PATTERN}.mp4
RTPCAPS='application/x-rtp,media=(string)video,clock-rate=(int)90000,encoding-name=(string)H264,payload=(int)96'

make_clip() {
    N=$((FPS * SECS))
    echo "encoding $N frames ${W}x${H}@${FPS} ${BR} bps -> $CLIP"
    gst-launch-0.10 videotestsrc num-buffers=$N pattern=$PATTERN \
        ! "video/x-raw-yuv,format=(fourcc)I420,width=(int)$W,height=(int)$H,framerate=(fraction)$FPS/1" \
        ! vpuenc codec=avc bitrate=$BR gopsize=$FPS seqheader-method=1 \
        ! mp4mux ! filesink location=$CLIP
    ls -l $CLIP
}

send_clip() {
    # sync=true on udpsink paces packets by the clip's timestamps.
    # SoloLink 0.6.12 has qtdemux (.mp4). OpenSolo 4 has no qtdemux and its
    # aiurdemux won't preroll our clips, so use the .ts copy with tsdemux there.
    SRC=$CLIP; DEMUX=qtdemux
    if ! gst-inspect-0.10 qtdemux >/dev/null 2>&1; then
        SRC=${CLIP%.mp4}.ts; DEMUX=tsdemux
    fi
    gst-launch-0.10 -q filesrc location=$SRC ! $DEMUX \
        ! rtph264pay config-interval=1 pt=96 \
        ! udpsink host=127.0.0.1 port=$PORT sync=true
}

case "$MODE" in
make) make_clip ;;
send) send_clip ;;
test)
    [ -f "$CLIP" ] || [ -f "${CLIP%.mp4}.ts" ] || { echo "no clip $CLIP, run: $0 make $W $H $FPS"; exit 1; }
    # UDPBUF=2097152 tests the socket buffer start-video.sh uses (needs rmem_max >= it).
    if [ -n "$UDPBUF" ] && [ "$(cat /proc/sys/net/core/rmem_max)" -lt "$UDPBUF" ]; then
        echo $UDPBUF > /proc/sys/net/core/rmem_max
    fi
    E0=$(awk '/^Udp: [0-9]/ {print $6}' /proc/net/snmp)
    gst-launch-0.10 -v udpsrc port=$PORT ${UDPBUF:+buffer-size=$UDPBUF} caps="$RTPCAPS" \
        ! rtph264depay ! vpudec low-latency=true framedrop=false \
        ! mfw_v4lsink sync=false > /tmp/clip-rx.log 2>&1 &
    RX=$!
    sleep 3
    T0=$(cut -d' ' -f1 /proc/uptime)
    send_clip &
    TX=$!
    sleep 5; echo "--- top while playing"; top -bn1 | head -n 8
    wait $TX
    T1=$(cut -d' ' -f1 /proc/uptime)
    sleep 1; kill -INT $RX; sleep 2; kill $RX 2>/dev/null
    E1=$(awk '/^Udp: [0-9]/ {print $6}' /proc/net/snmp)
    echo "send took $T0 -> $T1 s (uptime); UDP RcvbufErrors +$((E1 - E0)) (UDPBUF=${UDPBUF:-default})"
    grep -E 'vpudec0.GstPad:src: caps = video|render fps|Total rendered|ERROR' /tmp/clip-rx.log
    ;;
*) echo "usage: $0 make|send|test W H FPS [SECS BITRATE]"; exit 1 ;;
esac
