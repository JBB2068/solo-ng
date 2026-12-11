#!/bin/sh
# /opt/solo-openipc/settings-mode.sh
# Share the single Wi-Fi card between video and the phone settings page.
#
#   settings-mode.sh on       pause video + radio link, bring the SoloLink AP back,
#                             show "Settings 10.1.1.1" on the controller screen
#   settings-mode.sh off      back to video (only if the card can tune $CHANNEL;
#                             otherwise the AP simply stays up)
#   settings-mode.sh toggle   used by the Preset 1 + Preset 2 hold (rc_bridge.py)
#   settings-mode.sh apply    restart the RC bridge so saved settings take effect
#   settings-mode.sh status
#
# The RC bridge and the settings server keep running in both modes.
# "on" and "apply" (which restarts the bridge) are refused while the vehicle
# is armed, so the stick link is never paused in flight.

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
. $BASE/lib.sh
mkdir -p $LOG_DIR
exec >>$LOG_DIR/settings-mode.log 2>&1
echo "=== settings-mode $1 $(date)"

video_on() {
    if card_can_tune; then
        $BASE/start-video.sh && $BASE/start-rc.sh --radio-only
    else
        echo "card can't tune channel $CHANNEL: staying on the AP"
    fi
}

case "$1" in
on|apply)
    # Never pause the stick link while the vehicle is armed.
    if vehicle_armed; then
        echo "vehicle armed: refusing $1"
        exit 2
    fi ;;
esac

case "$1" in
on)
    touch $SETTINGS_FLAG
    echo "Settings ${SETTINGS_IP:-10.1.1.1}" > $SHOT_FILE
    $BASE/stop-rc.sh --radio-only
    if [ -e /var/run/solo-openipc-video.run ] || ! [ -e /sys/class/net/wlan0-ap ]; then
        $BASE/stop-video.sh      # also restores wlan0-ap + hostapd
    fi
    echo "settings mode on" ;;
off)
    rm -f $SETTINGS_FLAG $SHOT_FILE
    video_on
    echo "settings mode off" ;;
toggle)
    if [ -e $SETTINGS_FLAG ]; then exec sh $0 off; else exec sh $0 on; fi ;;
apply)
    # Restart the bridge (picks up RC/idle settings); radio too if video runs.
    if [ -e /var/run/solo-openipc-video.run ] && [ ! -e $SETTINGS_FLAG ]; then
        $BASE/start-rc.sh
    else
        $BASE/start-rc.sh --no-radio
    fi ;;
status)
    [ -e $SETTINGS_FLAG ] && echo settings || echo video ;;
*)
    echo "usage: $0 on|off|toggle|apply|status"; exit 1 ;;
esac
