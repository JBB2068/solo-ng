#!/bin/sh
# /opt/solo-openipc/status-air.sh   (3DR Solo drone) - what is running and how the link looks.
BASE=/opt/solo-openipc
. $BASE/etc/air.conf
. $BASE/lib-air.sh

[ -e $AIR_RUN ] && echo "mode: OpenIPC air (WFB-NG)" || echo "mode: stock SoloLink"
echo "runlevel: $(runlevel)"
cat $AIR_STATUS 2>/dev/null
iw dev $WLAN_IF info 2>/dev/null | grep -E 'type|channel|txpower'
echo "-- processes"
# not "ps": it hangs on a process stuck in the kernel (see lib-air.sh pids_of)
for n in wfb_rx wfb_tx pixrc gst-launch-0.10 telem_forwarder vidlaunch wpa_supplicant; do
    for p in $(pids_of $n); do echo "$p $n $(awk '{print $3}' /proc/$p/stat)"; done
done
for p in $(pids_of_py mav_serial.py) $(pids_of_py pair_solo.py); do echo "$p $(tr '\0' ' ' < /proc/$p/cmdline | cut -c1-60)"; done
echo "-- mav_serial"; tail -n 2 $LOG_DIR/mav_serial.log 2>/dev/null
echo "-- wfb_rx (uplink)"; tail -n 3 $LOG_DIR/wfb_rx-mav.log 2>/dev/null
echo "-- wfb_tx (video)"; tail -n 2 $LOG_DIR/wfb_tx-video.log 2>/dev/null
echo "-- pixrc"; tail -n 2 /log/3dr-rc.log 2>/dev/null
