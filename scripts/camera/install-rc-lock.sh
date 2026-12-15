#!/bin/sh
# install-rc-lock.sh - run ON an OpenIPC WFB-NG camera (BusyBox sh), on the bench, disarmed:
# it restarts the camera's radio (video and sticks stop for a few seconds).
#
# Puts rc_lock (build/rc_lock) between wfb_rx and mavfwd, so only one controller's sticks
# reach the flight controller until the vehicle disarms. docs/air-unit-settings.md,
# "One controller at a time".
#
#   sh install-rc-lock.sh /tmp/rc_lock.arm     install (or update the binary) and restart the radio
#   sh install-rc-lock.sh --undo               restore /usr/bin/wifibroadcast and restart the radio
#
# The only edit: start_telemetry() in /usr/bin/wifibroadcast gets rc_lock and moves mavfwd's ports
# (backup /usr/bin/wifibroadcast.bak).
#   before: wfb_rx -> 14550 -> mavfwd -> 14551 -> wfb_tx
#   after:  wfb_rx -> 14550 -> rc_lock -> 14549 -> mavfwd -> 14553 -> rc_lock -> 14551 -> wfb_tx
# rc_lock runs in a respawn loop: if it ever exits, it is back within 1 s.
set -e
WB=/usr/bin/wifibroadcast
BIN=/usr/bin/rc_lock

stop_rc_lock() {
    [ -f /var/run/rc_lock.pid ] && kill "$(cat /var/run/rc_lock.pid)" 2>/dev/null || true
    killall -q rc_lock 2>/dev/null || true
    rm -f /var/run/rc_lock.pid
}

restart_radio() {
    echo "restarting the radio (wifibroadcast start)..."
    $WB start </dev/null >/dev/null 2>&1 &
    # The radio restart can take over 6 s (RunCam WiFiLink 2): wait up to 30 s for mavfwd.
    i=0
    while [ $i -lt 30 ]; do
        sleep 1; i=$((i + 1))
        pidof mavfwd >/dev/null && { [ -f $WB.bak ] && ! grep -q /usr/bin/rc_lock $WB || pidof rc_lock >/dev/null; } && break
    done
    sleep 1
}

if [ "$1" = "--undo" ]; then
    [ -f $WB.bak ] || { echo "no $WB.bak"; exit 1; }
    cp -p $WB.bak $WB
    stop_rc_lock
    restart_radio
    pidof mavfwd >/dev/null && echo "rc_lock removed; mavfwd running as before" || echo "mavfwd NOT running"
    exit 0
fi

SRC=${1:-/tmp/rc_lock.arm}
[ -f "$SRC" ] || { echo "usage: $0 /path/to/rc_lock.arm | --undo"; exit 1; }
cp "$SRC" $BIN.new && chmod 755 $BIN.new
$BIN.new -x 2>&1 | grep -q usage || { rm -f $BIN.new; echo "rc_lock does not run on this camera"; exit 1; }
mv $BIN.new $BIN

if ! grep -q /usr/bin/rc_lock $WB; then
    # Anchor: OpenIPC's start_telemetry() line   load_wfb 144 16 "$port_rx" "$port_tx"
    # After it, rc_lock takes those two ports and the router (mavfwd) gets 14549 / 14553.
    n=$(grep -c '^[[:space:]]*load_wfb 144 16 "$port_rx" "$port_tx"' $WB || true)
    [ "$n" = 1 ] || { echo "telemetry line in $WB not as expected ($n matches); nothing changed"; exit 1; }
    [ -f $WB.bak ] || cp -p $WB $WB.bak
    awk '
    { print }
    /^[ \t]*load_wfb 144 16 "\$port_rx" "\$port_tx"/ {
        ind = $0; sub(/[^ \t].*$/, "", ind)
        print ind "# Solo-NG rc_lock (docs/air-unit-settings.md): one controller until disarmed."
        print ind "[ -f /var/run/rc_lock.pid ] && kill $(cat /var/run/rc_lock.pid) 2>/dev/null; killall -q rc_lock"
        print ind "(while :; do /usr/bin/rc_lock -u \"$port_rx\" -U 14549 -d 14553 -D \"$port_tx\" 2>&1 | logger -t rc_lock; sleep 1; done) </dev/null >/dev/null 2>&1 &"
        print ind "echo $! > /var/run/rc_lock.pid"
        print ind "port_rx=14549"
        print ind "port_tx=14553"
    }' $WB > $WB.new
    sh -n $WB.new || { rm -f $WB.new; echo "edited script does not parse; nothing changed"; exit 1; }
    chmod 755 $WB.new && mv $WB.new $WB
    echo "patched $WB (backup $WB.bak)"
fi

stop_rc_lock
restart_radio
if pidof rc_lock >/dev/null && pidof mavfwd >/dev/null; then
    echo "rc_lock running:"; cat /tmp/rc_lock.status
else
    echo "rc_lock or mavfwd NOT running; undo with: sh $0 --undo"; exit 1
fi
