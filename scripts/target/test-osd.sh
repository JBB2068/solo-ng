#!/bin/sh
# HDMI OSD bench test (no radio): plays the 720p test clip through the real
# decoder and draws the OSD over it, then reports decoded frames with and
# without the OSD so its cost on the decode path is visible.
#
#   sh /opt/solo-openipc/test-osd.sh            fps with/without OSD (demo values)
#   SHOW=60 sh /opt/solo-openipc/test-osd.sh    also leave clip + OSD looping 60 s for a look
#   TELEM=1 ...                                 OSD fed by test-rc-bridge.sh's fake vehicle
#                                               instead of --demo values
#   STYLE=classic ...                           bin/osd.py instead of bin/hdmi_osd (panels)
#
# Uses the Phase 3 x264 clips in /log (see test-video-clip.sh).
BASE=/opt/solo-openipc
W=${W:-1280}; H=${H:-720}; FPS=${FPS:-60}
export PATTERN=${PATTERN:-x264high}   # /log/solo-openipc-test-1280x720-60-x264high.ts
CLIPTEST=$BASE/test-video-clip.sh
. $BASE/etc/openipc.conf
STYLE=${STYLE:-${OSD_STYLE:-panels}}
[ -x $BASE/bin/hdmi_osd ] || STYLE=classic
SPLASH_RAW=/var/run/solo-openipc-splash.raw
[ -s $SPLASH_RAW ] || zcat $BASE/share/solo-ng.fb.gz > $SPLASH_RAW 2>/dev/null
start_osd() {   # $1 = --demo or nothing
    if [ "$STYLE" = classic ]; then
        python $BASE/bin/osd.py $1 > /tmp/osd-test.log 2>&1 &
    else
        $BASE/bin/hdmi_osd -v --fb /dev/fb0 --alpha key --sniff-port 0 --extras-port 0 \
            --udp ${OSD_PORT:-14650} --settings $BASE/etc/openipc.conf --splash $SPLASH_RAW \
            --disable-file /var/run/solo-openipc-osd.disable $1 > /tmp/osd-test.log 2>&1 &
    fi
    OSDPID=$!
}

run_clip() {
    sh $CLIPTEST test $W $H $FPS 2>&1 | grep -E 'Total rendered|RcvbufErrors|ERROR'
}

echo "== without OSD"
run_clip

echo "== with OSD ($STYLE)"
start_osd --demo
sleep 6
cpu() { awk '{print $14 + $15}' /proc/$OSDPID/stat; }   # utime+stime, clock ticks
C0=$(cpu); T0=$(cut -d' ' -f1 /proc/uptime)
run_clip
C1=$(cpu); T1=$(cut -d' ' -f1 /proc/uptime)
echo "--- osd cpu while the clip played: $(awk -v c=$((C1 - C0)) -v a=$T0 -v b=$T1 'BEGIN {printf "%.1f%%", c / (b - a)}')"

if [ -n "$SHOW" ]; then
    echo "== showing clip + OSD for $SHOW s"
    if [ -n "$TELEM" ]; then
        kill $OSDPID; sleep 2
        start_osd
        (SECS=$SHOW KEEP=1 sh $BASE/test-rc-bridge.sh >/dev/null 2>&1 &)
    fi
    END=$(( $(cut -d. -f1 /proc/uptime) + SHOW ))
    while [ $(cut -d. -f1 /proc/uptime) -lt $END ]; do run_clip >/dev/null; done
fi
kill $OSDPID; sleep 3
cat /tmp/osd-test.log
echo "fb0 at $(cat /sys/class/graphics/fb0/bits_per_pixel) bpp"
