#!/bin/sh
# Send a test clip from the dev host (WSL2) to Artoo as H.264 RTP over the
# SoloLink Wi-Fi, so the controller only receives and decodes (like wfb_rx output).
#   sh scripts/host/send-test-rtp.sh [clip] [host] [port]
CLIP=${1:-build/out/clips/solo-openipc-test-1920x1080-30-x264high.ts}
HOST=${2:-10.1.1.1}
PORT=${3:-5600}
exec ffmpeg -loglevel error -re -i "$CLIP" -an -c:v copy -f rtp -payload_type 96 \
    "rtp://$HOST:$PORT?pkt_size=1400"
