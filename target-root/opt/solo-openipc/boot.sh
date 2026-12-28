#!/bin/sh
# /opt/solo-openipc/boot.sh
# Started once at boot by /etc/rc.local (installed by install-boot-default.sh).
# Runs before init starts the stock stm32 daemon, so /var/run/solo.ip is ours
# before stm32 first reads it.
#
# The controller always boots as a stock Solo controller. The phone settings
# server (web/settings_server.py) always runs; it is reachable whenever the AP
# is up (settings mode: hold Preset 1 + Preset 2).
# VEHICLE (docs/vehicle-choice.md): solo = stock SoloLink;
# camera = straight into Solo-NG with the OpenIPC camera (solo-ng-mode.sh camera);
# ask = choose on the controller screen (bin/boot_ask.py). solo_ng (WFB-NG 2.4 GHz
# with the Solo) was removed on 2026-12-13: a saved solo_ng now boots as solo.
# To skip everything for one boot: touch /opt/solo-openipc/etc/no-boot

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
. $BASE/lib.sh
mkdir -p $LOG_DIR
exec >>$LOG_DIR/boot.log 2>&1
echo "=== boot $(date) VEHICLE=${VEHICLE:-solo}"
# rc.local can run again on a runlevel change (stock mode goes 3 -> 4): once per boot.
[ -e /var/run/solo-openipc-boot.done ] && { echo "already ran this boot"; exit 0; }
touch /var/run/solo-openipc-boot.done

# VEHICLE=solo_ng (WFB-NG 2.4 GHz with the Solo) was removed on 2026-12-13:
# a controller that still has it saved becomes Stock SoloLink, once.
if [ "$VEHICLE" = solo_ng ]; then
    sed -i 's/^VEHICLE=solo_ng/VEHICLE=solo/' $BASE/etc/openipc.conf
    VEHICLE=solo
    echo "VEHICLE=solo_ng is no longer offered: set to solo"
fi

if [ -e $BASE/etc/no-boot ]; then
    echo "skipped: $BASE/etc/no-boot exists"
    exit 0
fi

# An Open Solo update (sololink_config --update-apply) deletes /etc/inittab, and with it the lines
# that keep stm32 and telem_ctrl small (Open Solo 4.0.0; 4.1.0 has them itself, and the HDMI line is never
# touched). Usually there is nothing to do and nothing is written. Before anything else that needs memory.
[ -r $BASE/install-boot-default.sh ] && sh $BASE/install-boot-default.sh --repair

# Solo Web Utility's overlay installed again since? Two must not run (it would start later, in rc 4).
sh $BASE/old-overlay.sh take-over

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

# http://10.1.1.1/ = Solo Web Utility on the Solo (the settings server then leaves port 80 alone).
if [ "${WEB_FRONT:-0}" = 1 ] && [ -x $BASE/bin/web_front ]; then
    touch /var/run/solo-openipc-front.run
    (
        while [ -e /var/run/solo-openipc-front.run ]; do
            $BASE/bin/web_front >>$LOG_DIR/web_front.log 2>&1
            sleep 2
        done
    ) &
    echo "web front loop pid $!"
fi

# Another Wi-Fi card than last time? Make the SoloLink settings fit it (changes
# something only at the first start after a swap).
echo "wifi-card: $(sh $BASE/wifi-card.sh 2>&1 | tr '\n' ' ')"

# AP watchdog: the WLE200NX never finishes the stock hostapd's channel scan, so
# check the SoloLink AP really beacons and start it on a fixed channel if not.
( sh $BASE/ap-watchdog.sh ) >/dev/null 2>&1 &

# Solo-NG picture on HDMI straight away, so the A / B question at power-on and the wait
# for the Solo show it (stock_menu.py and its OSD start only once a Solo is paired).
if [ -n "$SPLASH" ] && [ -r "$SPLASH" ] && [ "$(cat /sys/class/graphics/fb0/bits_per_pixel 2>/dev/null)" = 16 ]; then
    zcat "$SPLASH" > /dev/fb0 2>/dev/null && echo "splash $SPLASH"
fi

# Normal 3DR controller (stock inittab entries active). Only the A + B switch watcher runs;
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

# Small "NG v<release> <build date>" (e.g. NG v2.0.0 20261219) on the controller screen's
# "waiting for Solo" page (screen firmware 4.0.0-ng4 or later keeps it until power-off).
# RELEASE is the Solo-NG version number, VERSION the build (date-commit). stm32 starts after
# rc.local, so send it a few times.
case "$(cat /STM_VERSION 2>/dev/null)" in
*-ng*)
    TAG="NG v$(cat $BASE/RELEASE 2>/dev/null) $(cut -d- -f1 $BASE/VERSION 2>/dev/null)"
    ( n=0; while [ $n -lt 24 ]; do
        python $BASE/bin/screen_page.py --tag "$TAG"; sleep 5; n=$((n + 1))
      done ) >/dev/null 2>&1 & ;;
esac
rm -f $CAMERA_FLAG
# etc/last-boot: the mode booted last time, which Ask at bootup uses when nobody answers.
case "${VEHICLE:-solo}" in
solo) echo solo > $BASE/etc/last-boot ;;
camera)
    echo camera > $BASE/etc/last-boot
    # OpenIPC 5 GHz camera, no Solo: straight into Solo-NG. Detached, because
    # rc.local runs inside init's "rc 3" and pair_server (which it waits for)
    # only starts after that. Stays in stock mode if the card can't tune
    # CAMERA_CHANNEL.
    ( sh $BASE/solo-ng-mode.sh camera --boot ) >/dev/null 2>&1 &
    echo "VEHICLE=camera: solo-ng-mode.sh camera started (pid $!)" ;;
ask)
    # Ask on the controller's screen (A = stock, B = camera); no answer = last boot.
    # While it asks, /var/run/solo-openipc-asking keeps the stock OSD (mode_watch.py) off the HDMI picture.
    touch /var/run/solo-openipc-asking
    ( sleep 3; python $BASE/bin/boot_ask.py; rm -f /var/run/solo-openipc-asking ) >>$LOG_DIR/boot_ask.log 2>&1 &
    echo "VEHICLE=ask: boot_ask.py started (pid $!)" ;;
esac
echo "boot done"
exit 0
