#!/bin/sh
# /opt/solo-openipc/stop-air.sh   (3DR Solo drone)
# Undo start-air.sh and hand the Solo back to the stock SoloLink link.
#
# REFUSES (exit 1) while the flight controller is armed or its last known
# state was armed: stopping would cut the stick link. There is no override;
# land and disarm first (or power-cycle on the ground).
#
#   stop-air.sh          stop WFB-NG, card back to managed, restart
#                        wpa_supplicant and the pairing daemon (it switches
#                        back to runlevel 4 once the controller answers)

BASE=/opt/solo-openipc
. $BASE/etc/air.conf
. $BASE/lib-air.sh

mkdir -p $LOG_DIR
exec >>$LOG_DIR/start-air.log 2>&1
echo "=== stop-air $(date)"
# Twice on the bench a revert run ended part-way with nothing logged (once a BusyBox
# sh segfault): ignore stray signals and log each step (synced) to see where.
trap '' HUP INT TERM
step() { echo "$(date +%T) $*"; sync; }

if vehicle_armed; then
    echo "REFUSED: vehicle armed (last known state), the stick link stays up"
    exit 1
fi

rm -f $AIR_RUN
# The revert timer may be the caller; don't kill our own parent.
if [ -s $PIDDIR/solo-openipc-revert.pid ]; then
    rp=$(cat $PIDDIR/solo-openipc-revert.pid)
    [ "$rp" != "$PPID" ] && kill $rp 2>/dev/null
    rm -f $PIDDIR/solo-openipc-revert.pid
fi
step "stopping loops"
# The encoder first, and gently: SIGINT makes gst-launch take the pipeline to
# NULL, so mfw_v4lsrc stops the HDMI capture (STREAMOFF) before it exits. Killed
# with SIGTERM the capture DMA seemed to keep writing frames into freed memory:
# afterwards every GStreamer plugin (and the stock vidlaunch) segfaulted on load,
# with image bytes in place of type names, until a reboot (bench 2026-12-04).
stop_encoder() {
    stop_loop_only gst-video
    gp="$(cat $PIDDIR/solo-openipc-gst-video.child 2>/dev/null) $(pids_of gst-launch-0.10)"
    for p in $gp; do kill -INT $p 2>/dev/null; done
    i=0
    while [ $i -lt 6 ] && [ -n "$(pids_of gst-launch-0.10)" ]; do sleep 1; i=$((i + 1)); done
    for p in $(pids_of gst-launch-0.10); do echo "encoder $p ignored SIGINT, SIGTERM"; kill $p 2>/dev/null; done
    rm -f $PIDDIR/solo-openipc-gst-video.child
}
stop_encoder
for n in udpq-video wfb_tx-video mav_serial pixrc wfb_tx-mav wfb_rx-mav; do
    stop_loop $n
done
step "stragglers"
for p in $(pids_of wfb_tx) $(pids_of wfb_rx); do kill $p 2>/dev/null; done
[ -e $PIDDIR/solo-openipc-runlevel ] && for p in $(pids_of pixrc); do kill $p 2>/dev/null; done
for p in $(pids_of gst-launch-0.10); do kill $p 2>/dev/null; done
sleep 1

# Stock video (vidlaunch) needs working GStreamer plugins. If they no longer
# load, drop the page cache (corrupted library pages are read again from
# flash); if that doesn't help, reboot: the Solo is disarmed here (checked
# above) and comes back paired in stock mode.
step "gstreamer check"
if ! gst-inspect-0.10 mfw_v4lsrc >/dev/null 2>&1; then
    echo "GStreamer plugins fail to load: dropping caches"
    sync; echo 3 > /proc/sys/vm/drop_caches
    if ! gst-inspect-0.10 mfw_v4lsrc >/dev/null 2>&1; then
        if vehicle_armed; then
            echo "GStreamer still broken, armed: no reboot (stock video stays off)"
        else
            step "GStreamer still broken: rebooting"
            sync; reboot; exit 0
        fi
    else
        echo "GStreamer ok after dropping caches"
    fi
fi

# Card back to a station interface, without start-air.sh's rate mask.
step "wlan back to managed"
iw dev $WLAN_IF set bitrates 2>/dev/null
ip link set $WLAN_IF down
iw dev $WLAN_IF set type managed
ip link set $WLAN_IF up
# start-air.sh raised rmem_max for wfb_tx -R; put the stock value back.
if [ -e $PIDDIR/solo-openipc-rmem_max ]; then
    cat $PIDDIR/solo-openipc-rmem_max > /proc/sys/net/core/rmem_max
    rm -f $PIDDIR/solo-openipc-rmem_max
fi

step "wpa_supplicant"
trap - HUP INT TERM   # wpa_supplicant must not inherit ignored signals
# wpa_supplicant with the command line it had before.
if [ -s $PIDDIR/solo-openipc-wpa.cmd ] && [ -z "$(pids_of wpa_supplicant)" ]; then
    sh -c "$(cat $PIDDIR/solo-openipc-wpa.cmd)" && echo "wpa_supplicant restarted"
fi
rm -f $PIDDIR/solo-openipc-wpa.cmd

step "pairing daemon"
# Pairing daemon: resume and kill it so init respawns a fresh one, which
# reconnects to the controller and switches to runlevel 4 (stock flight code).
if [ -s $PIDDIR/solo-openipc-pair.stopped ]; then
    for p in $(cat $PIDDIR/solo-openipc-pair.stopped); do kill -CONT $p 2>/dev/null; kill $p 2>/dev/null; done
elif [ -e $PIDDIR/solo-openipc-runlevel ]; then
    # start-air.sh died between "init 3" and pausing the daemon (bench 2026-12-10):
    # it must start afresh too, or nothing goes back to runlevel 4.
    for p in $(pids_of_py pair_solo.py); do kill $p 2>/dev/null; done
fi
rm -f $PIDDIR/solo-openipc-pair.stopped $PIDDIR/solo-openipc-runlevel
touch $AIR_STOPPED
echo "stopped; runlevel $(runlevel), the pairing daemon will bring back runlevel 4 when the controller answers"
