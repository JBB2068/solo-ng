# /opt/solo-openipc/lib.sh - shared helpers, sourced after etc/openipc.conf

# Children inherit the CPU priority of whatever ran this script: the HDMI menu (low) or
# rc_bridge.py (high). Start every script at 0, so the sticks always get their -10 and
# the video / OSD never run level with them. Each "Save" in the menu used to cost the
# bridge 5 steps: 97 -> 70 -> 25 stick updates/s (2026-12-14, jerky plane surfaces).
renice 0 $$ >/dev/null 2>&1

# run_logged PIDFILE LOGFILE command...: start command in the background with its output
# going through a pipe to cat, which appends it to LOGFILE; PIDFILE gets the command's pid.
# The wfb programs are single-threaded and write a stats line every second. Written
# straight to /log, that write waited up to ~1 s whenever the eMMC was busy (ext3 commits,
# the DVR recording); meanwhile wfb_tx read no stick packets, then sent the backlog at
# once into its 8-packet queue and dropped most of it. Through the pipe (64 KB) only cat
# waits. Bench 2026-12-18, storage busy: 5 drop seconds in 240 s before, 0 in 300 s after.
run_logged() {
    _pf=$1; _lf=$2; shift 2
    rm -f $_pf
    ( "$@" 2>&1 & echo $! > $_pf; wait 2>/dev/null ) 2>/dev/null | cat >> $_lf &
    _n=0
    while [ ! -s $_pf ] && [ $_n -lt 50 ]; do usleep 20000; _n=$((_n + 1)); done
    RUN_PID=$(cat $_pf 2>/dev/null)
}

# True if the Wi-Fi card can tune $CHANNEL (e.g. 161 = 5805 MHz needs the
# 5 GHz WLE200NX; the stock card is 2.4 GHz only). Putting a card that can't
# tune the channel into monitor mode would just take the AP down for nothing.
card_can_tune() {
    iw phy ${WLAN_PHY:-phy0} info 2>/dev/null | grep "MHz \[$CHANNEL\]" | grep -qv disabled
}

# Settings mode: AP up for the phone page, video and radio link paused.
SETTINGS_FLAG=/var/run/solo-openipc-settings
SHOT_FILE=/var/run/solo-openipc-shot.txt   # rc_bridge shows this in the screen's top bar
# Exists while Solo-NG runs with an OpenIPC camera (VEHICLE=camera,
# solo-ng-mode.sh camera): IP tunnel on.
CAMERA_FLAG=/var/run/solo-openipc-camera

# CAMERA_CHANNEL is the OpenIPC camera's channel (5.8 GHz). In camera mode every
# script uses it as CHANNEL.
camera_channel() { [ -n "$CAMERA_CHANNEL" ] && CHANNEL=$CAMERA_CHANNEL; }
# The camera's radio as last set (bin/camera.py --sync writes it). Camera mode starts
# the controller's radio there, so the link comes up even after the phone page or the
# HDMI menu saved a new channel / width / link ID; camera.py --sync then moves both.
CAMERA_LINK_FILE=${BASE:-/opt/solo-openipc}/etc/camera-link.conf
camera_link() {
    camera_channel
    [ -r $CAMERA_LINK_FILE ] || return 0
    LINK_CHANNEL= LINK_BW= LINK_LINK_ID=
    . $CAMERA_LINK_FILE
    [ -n "$LINK_CHANNEL" ] && CHANNEL=$LINK_CHANNEL
    [ -n "$LINK_BW" ] && BANDWIDTH=$LINK_BW
    [ -n "$LINK_LINK_ID" ] && LINK_ID=$LINK_LINK_ID
    return 0
}
[ -e $CAMERA_FLAG ] && camera_link

# True if the vehicle's last HEARTBEAT said armed (rc_bridge.py keeps the
# last known state, so a link loss while armed still counts as armed).
# Nothing may pause the RC override uplink then.
vehicle_armed() {
    # Not "grep -x": BusyBox 1.21.1's -x never matches here.
    grep -q '^veh_armed=1$' /var/run/solo-openipc-rc.status 2>/dev/null
}

# pids that have the VPU (/dev/mxc_vpu) open.
vpu_users() {
    for d in /proc/[0-9]*; do
        ls -l $d/fd 2>/dev/null | grep -q /dev/mxc_vpu && echo ${d#/proc/}
    done
}

# The i.MX VPU library keeps a process-shared mutex in /dev/shm/vss_shmem. A
# decoder killed while holding it (our gst-launch, or stock hdmiout when "init 3"
# kills it) leaves it locked for good, and the next VPU user waits on it forever:
# after a switch back to stock, hdmiout hung at "Creating HDMI pipeline" and HDMI
# showed only the splash (bench 2026-12-04). Once nothing has the VPU open, remove
# the files; the next VPU user creates them fresh. $1 = seconds to wait.
vpu_unlock() {
    n=${1:-5}
    while [ -n "$(vpu_users)" ]; do
        [ $n -le 0 ] && { echo "VPU still in use ($(vpu_users)), lock left alone"; return 1; }
        n=$((n - 1)); sleep 1
    done
    rm -f /dev/shm/vss_shmem /dev/shm/sem.vss_lock
}
