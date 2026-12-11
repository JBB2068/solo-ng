#!/bin/sh
# /opt/solo-openipc/boot.sh
# Started once at boot by /etc/rc.local (installed by install-boot-default.sh).
# Runs before init starts the stock stm32 daemon, so /var/run/solo.ip is ours
# before stm32 first reads it.
#
# BOOT_VIDEO in etc/openipc.conf:
#   0     RC bridge + idle screen only; the SoloLink AP stays up (SSH, phone)
#   1     also start 5.8 GHz video (takes the AP down: single Wi-Fi card)
#   auto  like 1 if the card can tune $CHANNEL, otherwise like 0
# The phone settings server (web/settings_server.py, port 8080) always runs; it
# is reachable whenever the AP is up (settings mode: hold Preset 1 + Preset 2).
# BOOT_MODE=stock + VEHICLE (docs/vehicle-choice.md): solo = stock SoloLink;
# camera = straight into Solo-NG with the OpenIPC camera (solo-ng-mode.sh camera);
# solo_ng = pair, then switch controller + Solo to WFB-NG (solo-ng-mode.sh ng-boot);
# ask = choose on the controller screen (bin/boot_ask.py).
# To skip everything for one boot: touch /opt/solo-openipc/etc/no-boot

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
. $BASE/lib.sh
mkdir -p $LOG_DIR
exec >>$LOG_DIR/boot.log 2>&1
echo "=== boot $(date) BOOT_MODE=${BOOT_MODE:-ng} BOOT_VIDEO=${BOOT_VIDEO:-0} VEHICLE=${VEHICLE:-solo}"
# rc.local can run again on a runlevel change (stock mode goes 3 -> 4): once per boot.
[ -e /var/run/solo-openipc-boot.done ] && { echo "already ran this boot"; exit 0; }
touch /var/run/solo-openipc-boot.done

if [ -e $BASE/etc/no-boot ]; then
    echo "skipped: $BASE/etc/no-boot exists"
    exit 0
fi

# Settings server, restarted if it dies.
if [ -r $BASE/web/settings_server.py ]; then
    touch /var/run/solo-openipc-web.run
    (
        while [ -e /var/run/solo-openipc-web.run ]; do
            python $BASE/web/settings_server.py >>$LOG_DIR/web.log 2>&1
            sleep 2
        done
    ) &
    echo "settings server loop pid $!"
fi

# Another Wi-Fi card than last time? Make the SoloLink settings fit it (changes
# something only at the first start after a swap).
echo "wifi-card: $(sh $BASE/wifi-card.sh 2>&1 | tr '\n' ' ')"

# AP watchdog: the WLE200NX never finishes the stock hostapd's channel scan, so
# check the SoloLink AP really beacons and start it on a fixed channel if not.
( sh $BASE/ap-watchdog.sh ) >/dev/null 2>&1 &

if [ "${BOOT_MODE:-ng}" = stock ]; then
    # Normal 3DR controller (stock inittab entries active, see
    # install-boot-default.sh --switch). Only the A + B switch watcher runs;
    # the RC bridge starts when solo-ng-mode.sh switches to Solo-NG.
    rm -f /var/run/solo-openipc-ng
    touch /var/run/solo-openipc-watch.run
    (
        while [ -e /var/run/solo-openipc-watch.run ]; do
            python $BASE/bin/mode_watch.py >>$LOG_DIR/mode_watch.log 2>&1
            sleep 2
        done
    ) &
    echo "stock mode; switch watcher loop pid $!"
    rm -f $CAMERA_FLAG
    case "${VEHICLE:-solo}" in
    camera)
        # OpenIPC 5 GHz camera, no Solo: straight into Solo-NG. Detached, because
        # rc.local runs inside init's "rc 3" and pair_server (which it waits for)
        # only starts after that. Stays in stock mode if the card can't tune
        # CAMERA_CHANNEL.
        ( sh $BASE/solo-ng-mode.sh camera --boot ) >/dev/null 2>&1 &
        echo "VEHICLE=camera: solo-ng-mode.sh camera started (pid $!)" ;;
    solo_ng)
        # WFB-NG 2.4 GHz with the Solo: pair as usual, then switch both (A + B).
        ( sleep 3; sh $BASE/solo-ng-mode.sh ng-boot ) >/dev/null 2>&1 &
        echo "VEHICLE=solo_ng: solo-ng-mode.sh ng-boot started (pid $!)" ;;
    ask)
        # Ask on the controller's screen (A / B / Pause), stock if nobody answers.
        ( sleep 3; python $BASE/bin/boot_ask.py ) >>$LOG_DIR/boot_ask.log 2>&1 &
        echo "VEHICLE=ask: boot_ask.py started (pid $!)" ;;
    esac
    echo "boot done"
    exit 0
fi

# Dedicated ground station: the camera flag turns the IP tunnel on (start-rc.sh).
rm -f $CAMERA_FLAG
[ "${VEHICLE:-solo}" = camera ] && { touch $CAMERA_FLAG; camera_channel; }

video=0
case "${BOOT_VIDEO:-0}" in
1) video=1 ;;
auto)
    if card_can_tune; then video=1; else echo "no card for channel $CHANNEL, video not started"; fi ;;
esac

if [ $video = 1 ]; then
    if $BASE/start-video.sh; then
        $BASE/start-rc.sh || { echo "start-rc with radio failed, bridge only"; $BASE/start-rc.sh --no-radio; }
    else
        echo "start-video failed, restoring the AP"
        $BASE/stop-video.sh
        $BASE/start-rc.sh --no-radio
    fi
else
    $BASE/start-rc.sh --no-radio
fi
echo "boot done"
exit 0
