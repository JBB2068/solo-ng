#!/bin/sh
# Bench test of the Solo's HDMI-in -> VPU H.264 pipelines, keeping Wi-Fi/SSH up.
# Stops the stock flight services with "init 3" (only if the FC reports
# disarmed), tries each pipeline for a fixed number of frames, then "init 4".
# Usage on the Solo (props off):  sh /tmp/test-solo-video.sh
BASE=/opt/solo-openipc
. $BASE/etc/air.conf
. $BASE/lib-air.sh
set -u

TELEM=$(pids_of '[t]elem_forwarder')
[ -n "$TELEM" ] && kill -STOP $TELEM
python $BASE/bin/mav_serial.py --check-armed 5; RC=$?
[ -n "$TELEM" ] && kill -CONT $TELEM
[ $RC = 0 ] || { echo "REFUSED: FC not reporting disarmed"; exit 1; }

RL=$(runlevel | awk '{print $2}')
[ "$RL" = 4 ] && init 3
for i in 1 2 3 4 5 6 7 8 9 10; do [ -z "$(pids_of '[v]idlaunch')" ] && break; sleep 1; done
echo "runlevel $(runlevel)"

ENC="vpuenc codec=6 bitrate=4000000 gopsize=30 framerate-nu=30 force-framerate=true seqheader-method=3"
try() {
    name=$1; shift
    echo "=== $name: $*"
    t0=$(date +%s)
    gst-launch-0.10 "$@" > /tmp/solo-video-$name.log 2>&1 &
    gp=$!
    n=0
    while kill -0 $gp 2>/dev/null && [ $n -lt 15 ]; do sleep 1; n=$((n + 1)); done
    kill -0 $gp 2>/dev/null && { kill $gp; echo "--- $name TIMEOUT (killed after 15 s)"; }
    grep -vE 'INFO|versions|plugin:|wrapper:|vpulib|firmware|build on|VERSION_INFOR|iram' /tmp/solo-video-$name.log | tail -n 8
    echo "--- $name took $(( $(date +%s) - t0 )) s"
}
case "${1:-all}" in
all)
try raw        mfw_v4lsrc num-buffers=60 ! fakesink
try raw-720    mfw_v4lsrc num-buffers=60 ! "video/x-raw-yuv,width=1280,height=720" ! fakesink
try enc-1080   mfw_v4lsrc num-buffers=90 fps-n=30 ! "video/x-raw-yuv,width=1920,height=1080" ! mfw_ipucsc ! $ENC ! fakesink
;;
esac
try enc-720-csc  mfw_v4lsrc num-buffers=90 fps-n=30 ! mfw_ipucsc ! "video/x-raw-yuv,width=1280,height=720" ! $ENC ! filesink location=/tmp/v720csc.h264
try enc-720-fmt  mfw_v4lsrc num-buffers=90 fps-n=30 ! "video/x-raw-yuv,format=(fourcc)I420,width=1280,height=720,framerate=30/1" ! $ENC ! filesink location=/tmp/v720fmt.h264
try enc-1080-file mfw_v4lsrc num-buffers=90 fps-n=30 ! "video/x-raw-yuv,width=1920,height=1080" ! mfw_ipucsc ! $ENC ! filesink location=/tmp/v1080.h264
try rtp-1080   mfw_v4lsrc num-buffers=90 fps-n=30 ! "video/x-raw-yuv,width=1920,height=1080" ! mfw_ipucsc ! $ENC \
               ! rtph264pay pt=96 mtu=1400 config-interval=1 ! udpsink host=127.0.0.1 port=5699 sync=false async=false
ls -l /tmp/*.h264; rm -f /tmp/*.h264
[ "$RL" = 4 ] && init 4
sleep 3
echo "runlevel $(runlevel)"
