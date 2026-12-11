#!/bin/sh
# customize.sh: RunCam WiFiLink receiver (OpenIPC SBC-GS 26.8, RK3566).
# The stock inittab runs /media/dvr/customize.sh from a FAT32 microSD at boot.
# This one only reads: it saves the HDMI output state to hdmi-dump/ on the card,
# to compare with the Artoo's HDMI (same Synopsys transmitter family).
# Delete the file from the card when done.

dump() {
    O=/media/dvr/hdmi-dump/$1
    mkdir -p "$O" || return
    mount | grep -q ' /sys/kernel/debug ' || mount -t debugfs none /sys/kernel/debug
    D=/sys/kernel/debug
    cat /etc/os-release /proc/uptime > "$O/version.txt" 2>&1
    for c in /sys/class/drm/card*-*; do
        n=$(basename "$c")
        echo "$n status=$(cat "$c/status") enabled=$(cat "$c/enabled")"
        cat "$c/modes"
        cat "$c/edid" > "$O/edid-$n.bin" 2>/dev/null
    done > "$O/connectors.txt" 2>&1
    cat "$D/dri/0/state" > "$O/dri-state.txt" 2>&1
    cat "$D/dri/0/summary" > "$O/vop-summary.txt" 2>&1
    grep -iE 'hdmi|vop|hpll|vpll' "$D/clk/clk_summary" > "$O/clk.txt" 2>&1
    grep -E '^PIXELPILOT_(SCREEN_MODE|AUDIO)' /etc/default/pixelpilot > "$O/pixelpilot.txt" 2>&1
    dmesg | grep -iE 'hdmi|drm|vop|edid' > "$O/dmesg.txt" 2>&1
    sync
    for f in status ctrl phy; do
        cat "$D/dw-hdmi/$f" > "$O/dw-hdmi-$f.txt" 2>&1
    done
    ls -R "$D/dw-hdmi" > "$O/dw-hdmi-ls.txt" 2>&1
    drm_info > "$O/drm_info.txt" 2>&1
    sync
    echo "done $1" >> /media/dvr/hdmi-dump/done.txt
    sync
}

# In the background, so the boot isn't held up. Two snapshots.
( sleep 25; dump first; sleep 30; dump second ) > /dev/null 2>&1 &
