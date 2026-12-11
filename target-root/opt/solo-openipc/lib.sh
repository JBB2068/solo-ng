# /opt/solo-openipc/lib.sh - shared helpers, sourced after etc/openipc.conf

# True if the Wi-Fi card can tune $CHANNEL (e.g. 161 = 5805 MHz needs the
# 5 GHz WLE200NX; the stock card is 2.4 GHz only). Putting a card that can't
# tune the channel into monitor mode would just take the AP down for nothing.
card_can_tune() {
    iw phy ${WLAN_PHY:-phy0} info 2>/dev/null | grep "MHz \[$CHANNEL\]" | grep -qv disabled
}

# Settings mode: AP up for the phone page, video and radio link paused.
SETTINGS_FLAG=/var/run/solo-openipc-settings
SHOT_FILE=/var/run/solo-openipc-shot.txt   # rc_bridge shows this in the screen's top bar
# Exists while Solo-NG runs with an OpenIPC camera instead of a Solo (VEHICLE=camera,
# solo-ng-mode.sh camera): no Solo handshake, no fallback to stock, IP tunnel on.
CAMERA_FLAG=/var/run/solo-openipc-camera

# Two links, two bands: CHANNEL is the Solo's WFB-NG channel (2.4 GHz with the stock
# card), CAMERA_CHANNEL the OpenIPC camera's (5.8 GHz Sphere Link). In camera mode
# every script uses CAMERA_CHANNEL as CHANNEL.
camera_channel() { [ -n "$CAMERA_CHANNEL" ] && CHANNEL=$CAMERA_CHANNEL; }
[ -e $CAMERA_FLAG ] && camera_channel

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
