# /opt/solo-openipc/lib-air.sh - shared helpers for the Solo (air) scripts,
# sourced after etc/air.conf

AIR_STATUS=/var/run/solo-openipc-air.status   # written by bin/mav_serial.py
AIR_RUN=/var/run/solo-openipc-air.run          # exists while OpenIPC air mode is on
PIDDIR=/var/run
AIR_STOPPED=/var/run/solo-openipc-air.stopped  # written by stop-air.sh once it has finished

# True if the flight controller's last HEARTBEAT said armed. mav_serial.py keeps
# the last known state, so losing the FC heartbeat while armed still counts as
# armed. Nothing may stop the RC path (wfb_rx uplink, mav_serial.py, pixrc) then.
vehicle_armed() {
    # Not "grep -x": BusyBox 1.21.1's -x never matches.
    grep -q '^veh_armed=1$' $AIR_STATUS 2>/dev/null
}

# Start "$@" in a loop that restarts it if it exits, while $AIR_RUN exists.
# $1 = name (pid file /var/run/solo-openipc-$1.pid, log $LOG_DIR/$1.log)
keep_running() {
    name=$1; shift
    (
        while [ -e $AIR_RUN ]; do
            "$@" >>$LOG_DIR/$name.log 2>&1 &
            echo $! > $PIDDIR/solo-openipc-$name.child
            wait $!
            [ -e $AIR_RUN ] && { echo "$(date) $name exited, restarting" >>$LOG_DIR/$name.log; sleep 1; }
        done
    ) &
    echo $! > $PIDDIR/solo-openipc-$name.pid
    echo "$name loop pid $!"
}

# Kill a keep_running loop, then its current child (pid saved by the loop).
# No /proc scan: the old version forked awk once per process, and stop-air.sh
# died there twice (bash SIGSEGV / malloc assertion, bench 2026-12-04).
stop_loop() {
    p=$PIDDIR/solo-openipc-$1.pid
    c=$PIDDIR/solo-openipc-$1.child
    [ -s $p ] && kill $(cat $p) 2>/dev/null
    [ -s $c ] && kill $(cat $c) 2>/dev/null
    rm -f $p $c
}

# Kill only a keep_running loop (no restart), leaving its current child running.
stop_loop_only() {
    p=$PIDDIR/solo-openipc-$1.pid
    [ -s $p ] && kill $(cat $p) 2>/dev/null
    rm -f $p
}
# pids whose process name (/proc/PID/comm, max 15 chars) is exactly $1.
# Not "ps": BusyBox ps reads every /proc/PID/cmdline, which blocks forever on a
# process stuck in the kernel. On the Solo that happens when init 3 kills the
# stock video capture (mxc_v4l_dqueue / "CSI stop timeout"): every later
# "ps | grep" hung, so start-air.sh / stop-air.sh never finished (bench 2026-12-03).
pids_of() {
    for d in /proc/[0-9]*; do
        c=
        read c < $d/comm 2>/dev/null
        [ "$c" = "$1" ] && echo ${d#/proc/}
    done
}

# python processes whose command line contains $1 (cmdline is read only for
# processes named "python", never for a possibly stuck capture process).
pids_of_py() {
    for p in $(pids_of python); do
        tr '\0' ' ' < /proc/$p/cmdline 2>/dev/null | grep -q "$1" && echo $p
    done
}
