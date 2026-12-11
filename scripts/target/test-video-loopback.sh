#!/bin/sh
# Phase 3 bench test: encode a test pattern on the i.MX6 VPU, send it as
# H.264 RTP to 127.0.0.1:5600, and decode/display it on HDMI with the same
# receive pipeline start-video.sh uses. No radio involved.
#
# Usage: sh test-video-loopback.sh [WIDTH] [HEIGHT] [FPS] [SECONDS] [BITRATE_BPS]
#   defaults: 1280 720 30 20 4000000
# Logs: /tmp/loopback-rx.log /tmp/loopback-tx.log

W=${1:-1280}
H=${2:-720}
FPS=${3:-30}
SECS=${4:-20}
BR=${5:-4000000}
PORT=5600

RTPCAPS='application/x-rtp,media=(string)video,clock-rate=(int)90000,encoding-name=(string)H264,payload=(int)96'

echo "loopback: ${W}x${H}@${FPS} ${BR} bps for ${SECS}s on udp ${PORT}"

gst-launch-0.10 -v udpsrc port=$PORT caps="$RTPCAPS" \
    ! rtph264depay \
    ! vpudec low-latency=true framedrop=false \
    ! mfw_v4lsink sync=false > /tmp/loopback-rx.log 2>&1 &
RX=$!
sleep 3

gst-launch-0.10 -v videotestsrc is-live=true pattern=${PATTERN:-ball} \
    ! "video/x-raw-yuv,format=(fourcc)I420,width=(int)$W,height=(int)$H,framerate=(fraction)$FPS/1" \
    ! vpuenc codec=avc bitrate=$BR gopsize=$FPS seqheader-method=3 \
    ! rtph264pay config-interval=1 pt=96 \
    ! udpsink host=127.0.0.1 port=$PORT > /tmp/loopback-tx.log 2>&1 &
TX=$!

sleep $((SECS / 2))
echo "--- top at mid-run"
top -bn1 | head -n 12
sleep $((SECS - SECS / 2))

kill -INT $TX 2>/dev/null; sleep 1
kill -INT $RX 2>/dev/null; sleep 2
kill $TX $RX 2>/dev/null

echo "=== TX log (tail)"; tail -n 20 /tmp/loopback-tx.log
echo "=== RX log (tail)"; tail -n 30 /tmp/loopback-rx.log
