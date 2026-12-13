#!/bin/sh
# /opt/solo-openipc/solo-ng-mode.sh
# Switch the controller between stock SoloLink and Solo-NG with an OpenIPC camera.
#
#   solo-ng-mode.sh ng       A + B in stock mode: camera mode, only with
#                            VEHICLE=camera and no Solo paired
#   solo-ng-mode.sh stock    Solo-NG off, SoloLink AP + pairing back (a Solo
#                            rejoins and the controller goes to runlevel 4)
#   solo-ng-mode.sh camera   Solo-NG with an OpenIPC camera (VEHICLE=camera); needs
#                            a card that can tune CAMERA_CHANNEL. "--boot" waits
#                            for pair_server first.
#   solo-ng-mode.sh status   prints "ng", "camera" or "stock"
#
# Triggers: hold A + B for 3 s (bin/mode_watch.py in stock mode), the settings page's
# Vehicle "Save and switch now", the HDMI menu, and boot.sh / boot_ask.py at power-on.
#
# Never pauses the stick link while the vehicle is armed: "stock" is refused if
# the last known state is armed. Runtime changes only; nothing under /etc is edited
# (the stock services come back by resuming pair_server, as at boot).

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
. $BASE/lib.sh
mkdir -p $LOG_DIR
exec >>$LOG_DIR/solo-ng-mode.log 2>&1
echo "=== solo-ng-mode $* $(date)"

MODE_FLAG=/var/run/solo-openipc-ng     # exists while in Solo-NG mode
PAIR_STOPPED=/var/run/solo-openipc-pair.stopped
LOCK=/var/run/solo-openipc-mode.lock

shot() { echo "$1" > $SHOT_FILE; }     # top-bar text while rc_bridge runs
# Why a switch didn't happen, for the controller screen (bin/mode_watch.py shows it
# for a few seconds in stock mode). 20 characters at most.
MSG_FILE=/var/run/solo-openipc-mode.msg
say() { echo "$1" | cut -c1-20 > $MSG_FILE; echo "screen: $1"; }

pair_pids() { ps w | grep '[p]air_server.py' | awk '{print $1}'; }

# One switch at a time.
if ! mkdir $LOCK 2>/dev/null; then
    echo "another switch is running"; exit 1
fi
trap 'rmdir $LOCK 2>/dev/null' EXIT

to_stock() {
    rm -f $MODE_FLAG $CAMERA_FLAG $SETTINGS_FLAG $SHOT_FILE
    # RC bridge off; stm32 restarts and goes back to the Solo's IP (start-rc.sh
    # kept it in /var/run/solo.ip.solo-openipc.bak).
    $BASE/stop-rc.sh --restart-stm32
    $BASE/stop-video.sh            # SoloLink AP, 10.1.1.1, DHCP back
    # Pairing daemon: resume and kill it so init respawns a fresh one. It finds
    # the Solo again and switches to runlevel 4 (stock flight daemons).
    if [ -s $PAIR_STOPPED ]; then
        for p in $(cat $PAIR_STOPPED); do kill -CONT $p 2>/dev/null; kill $p 2>/dev/null; done
    fi
    rm -f $PAIR_STOPPED
    echo "stock mode; runlevel $(runlevel)"
}

to_ng() {
    # Stock flight daemons off: pause pair_server (init would respawn it if
    # killed, and it would switch back to runlevel 4), then runlevel 3.
    rm -f $PAIR_STOPPED
    for p in $(pair_pids); do kill -STOP $p && echo $p >> $PAIR_STOPPED; done
    if [ "$(runlevel | awk '{print $2}')" = 4 ]; then
        init 3
        sleep 2
    fi
    echo "runlevel $(runlevel)"
    touch $MODE_FLAG
    # mode_watch.py stops bin/stock_menu.py (stock OSD + menu) on the flag; wait for it,
    # its ports and the HDMI plane are Solo-NG's now
    i=0
    while [ $i -lt 8 ] && grep -qs 'stock_menu[.]py' /proc/[0-9]*/cmdline; do sleep 1; i=$((i + 1)); done
    if $BASE/start-video.sh && $BASE/start-rc.sh --restart-stm32; then
        [ -e $CAMERA_FLAG ] && echo "Solo-NG mode (camera)" || echo "Solo-NG mode"
        if [ -e $CAMERA_FLAG ] && [ -e /var/run/solo-openipc-flash-camera ]; then
            echo "starting queued camera firmware update"
            python $BASE/bin/camera_flash.py >>$LOG_DIR/camera-flash.log 2>&1 &
        fi
    else
        echo "start failed, back to stock"
        to_stock
        say "Start failed: Stock"
        exit 1
    fi
}

case "$1" in
status)
    if [ -e $CAMERA_FLAG ]; then echo camera; elif [ -e $MODE_FLAG ]; then echo ng; else echo stock; fi ;;

ng)
    [ -e $MODE_FLAG ] && { echo "already in Solo-NG mode"; exit 0; }
    # The 3DR Solo only flies on stock SoloLink (WFB-NG with the Solo was deleted
    # on 2026-12-13). A + B starts camera mode, but only with VEHICLE=camera (with
    # solo / ask, A + B is just the stock pairing gesture) and never while a Solo
    # is paired (its stick link must not be dropped).
    SOLO=$(cat /var/run/solo.ip 2>/dev/null)
    if [ -n "$SOLO" ] && [ "$SOLO" != 127.0.0.1 ]; then
        echo "a Solo is paired ($SOLO): staying in stock mode"; say "Solo paired: Stock"; exit 1
    fi
    if [ "${VEHICLE:-solo}" = camera ]; then
        rmdir $LOCK; exec sh $0 camera
    fi
    echo "VEHICLE=${VEHICLE:-solo}: A + B does nothing"; exit 1 ;;

camera)
    # OpenIPC camera (Sphere Link) instead of a Solo: nothing to ask, and no
    # fallback to stock (rc_bridge.py skips it while $CAMERA_FLAG exists).
    [ -e $MODE_FLAG ] && { echo "already in Solo-NG mode"; exit 0; }
    camera_channel
    if ! card_can_tune; then
        echo "the Wi-Fi card can't tune channel $CHANNEL (CAMERA_CHANNEL): staying in stock mode"
        say "No 5GHz card: Stock"; exit 1
    fi
    # At boot pair_server may not be running yet; wait for it (up to 30 s), so it
    # is paused and can't pair a Solo and switch to runlevel 4 behind our back.
    if [ "$2" = --boot ]; then
        i=0
        while [ $i -lt 30 ] && [ -z "$(pair_pids)" ]; do i=$((i + 1)); sleep 1; done
        echo "pair_server: $(pair_pids) (waited ${i} s)"
    fi
    touch $CAMERA_FLAG
    to_ng ;;

stock)
    if vehicle_armed; then
        echo "REFUSED: vehicle armed (last known state)"; exit 2
    fi
    to_stock ;;

*)
    echo "usage: $0 ng|camera|stock|status"; exit 1 ;;
esac
