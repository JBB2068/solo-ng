#!/bin/sh
# Make realistic H.264 test clips on the dev host (WSL2 Ubuntu, needs ffmpeg).
# Moving test pattern + temporal noise so the encoder really spends the bitrate,
# like a camera feed. Copy to Artoo /log/ and play with test-video-clip.sh.
#
#   wsl -d Ubuntu -u root --cd "/mnt/c/Users/User/Documents/OpenIPC Artoo" -- sh scripts/host/make-test-clips.sh
set -e
OUT=build/out/clips
mkdir -p "$OUT"
for spec in "1920x1080 30 12M high" "1920x1080 30 12M main" "1280x720 60 8M high"; do
    set -- $spec
    SIZE=$1; FPS=$2; BR=$3; PROF=$4
    F="$OUT/solo-openipc-test-${SIZE}-${FPS}-x264${PROF}.mp4"
    echo "-> $F"
    ffmpeg -loglevel error -y -f lavfi -i "testsrc2=size=${SIZE}:rate=${FPS},noise=alls=12:allf=t" \
        -t 15 -c:v libx264 -profile:v "$PROF" -preset veryfast -tune zerolatency \
        -b:v "$BR" -maxrate "$BR" -bufsize 2M -g "$FPS" -pix_fmt yuv420p "$F"
    # MPEG-TS copy for OpenSolo 4, whose GStreamer has tsdemux but no qtdemux
    # (aiurdemux would not preroll these mp4s).
    ffmpeg -loglevel error -y -i "$F" -c copy -f mpegts "${F%.mp4}.ts"
done
ls -l "$OUT"
