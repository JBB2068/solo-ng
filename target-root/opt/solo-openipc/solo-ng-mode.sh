#!/bin/sh
# /opt/solo-openipc/solo-ng-mode.sh
# Switch the controller AND the paired Solo between stock SoloLink and Solo-NG.
#
#   solo-ng-mode.sh ng       ask the Solo to switch (it refuses if armed or hot),
#                            then: stock flight daemons off (runlevel 3, pairing
#                            paused), WFB-NG video + RC bridge on
#   solo-ng-mode.sh stock    Solo-NG off, SoloLink AP + pairing back (the Solo
#                            rejoins and the controller goes to runlevel 4)
#   solo-ng-mode.sh camera   Solo-NG with an OpenIPC camera (VEHICLE=camera): the
#                            same without asking a Solo; needs a card that can
#                            tune CAMERA_CHANNEL. "--boot" waits for pair_server first.
#   solo-ng-mode.sh ng-boot  at power-on (VEHICLE=solo_ng): wait for the Solo to pair,
#                            then "ng"; gives up after NG_BOOT_WAIT_S
#   solo-ng-mode.sh status   prints "ng", "camera" or "stock"
#
# Triggers: hold A + B for 3 s (bin/mode_watch.py in stock mode, bin/rc_bridge.py
# in Solo-NG mode, which first asks the Solo over the radio link and only runs
# "stock" once the Solo has agreed). rc_bridge.py also runs "stock --fallback" when
# the Solo-NG link has been silent for SWITCH_FALLBACK_S with the vehicle disarmed.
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
SOLO_CTL_PORT=${SOLO_CTL_PORT:-5710}

shot() { echo "$1" > $SHOT_FILE; }     # top-bar text while rc_bridge runs
# Why a switch didn't happen, for the controller screen (bin/mode_watch.py shows it
# for a few seconds in stock mode). 20 characters at most.
MSG_FILE=/var/run/solo-openipc-mode.msg
say() { [ -n "$QUIET" ] && return; echo "$1" | cut -c1-20 > $MSG_FILE; echo "screen: $1"; }
[ "$2" = --quiet ] && QUIET=1          # ng-boot's retries: only its final result is shown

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
    SOLO=$(cat /var/run/solo.ip 2>/dev/null)
    if [ -z "$SOLO" ] || [ "$SOLO" = 127.0.0.1 ]; then
        # VEHICLE=camera: A + B with no Solo starts camera mode. Not with
        # VEHICLE=solo, where A + B is also the stock pairing gesture.
        [ "${VEHICLE:-solo}" = camera ] && { rmdir $LOCK; exec sh $0 camera; }
        echo "no Solo paired (/var/run/solo.ip='$SOLO')"; say "No Solo paired"; exit 1
    fi
    if ! card_can_tune; then
        echo "the Wi-Fi card can't tune CHANNEL=$CHANNEL"; say "Card can't use ch$CHANNEL"; exit 1
    fi
    # Ask the Solo first: it checks armed state and temperature, and that its
    # channel, link_id and drone.key match ours (the phone page can sync them),
    # answers, then switches itself (bin/air_ctl.py on the Solo).
    DKEY=$(dirname $KEY)/drone.key
    KMD5=$(md5sum $DKEY 2>/dev/null | awk '{print $1}')
    ANS=$(python - "$SOLO" $SOLO_CTL_PORT "$CHANNEL" "$LINK_ID" "${KMD5:--}" <<'EOF'
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.settimeout(1.0)
msg = "SOLO-NG ng %s %s %s" % tuple(sys.argv[3:6])
for i in range(15):
    s.sendto(msg, (sys.argv[1], int(sys.argv[2])))
    try:
        d, a = s.recvfrom(256)
    except socket.timeout:
        continue
    if a[0] == sys.argv[1] and d.startswith("SOLO-NG "):
        print d[8:]
        sys.exit(0)
print "no answer"
EOF
)
    echo "Solo says: $ANS"
    case "$ANS" in
    ok*) ;;
    "no answer") say "Solo not answering"; exit 1 ;;
    *) say "Solo: $ANS"; exit 1 ;;
    esac
    to_ng ;;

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

ng-boot)
    # VEHICLE=solo_ng (or "WFB-NG 2.4 GHz" picked at power-on): let the stock pairing
    # find the Solo, then do what A + B does. Retries until NG_BOOT_WAIT_S (180) has
    # passed; if the Solo never agrees, the controller simply stays a stock 3DR controller.
    rmdir $LOCK; trap - EXIT      # each "ng" try takes the lock itself
    t0=$(date +%s)
    while [ $(( $(date +%s) - t0 )) -lt ${NG_BOOT_WAIT_S:-180} ]; do
        [ -e $MODE_FLAG ] && { echo "ng-boot: in Solo-NG mode"; exit 0; }
        SOLO=$(cat /var/run/solo.ip 2>/dev/null)
        if [ -n "$SOLO" ] && [ "$SOLO" != 127.0.0.1 ]; then
            sh $0 ng --quiet && { echo "ng-boot: switched after $(( $(date +%s) - t0 )) s"; exit 0; }
            exec >>$LOG_DIR/solo-ng-mode.log 2>&1
        fi
        sleep 5
    done
    echo "ng-boot: no switch within ${NG_BOOT_WAIT_S:-180} s, staying in stock mode"
    say "No WFB-NG: Stock"
    exit 1 ;;

stock)
    if vehicle_armed; then
        echo "REFUSED: vehicle armed (last known state)"; exit 2
    fi
    to_stock ;;

*)
    echo "usage: $0 ng|ng-boot|camera|stock|status"; exit 1 ;;
esac
