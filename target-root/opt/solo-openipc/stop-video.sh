#!/bin/sh
# /opt/solo-openipc/stop-video.sh
# Stop the Solo-NG video path and put the Wi-Fi card back as the SoloLink AP.
#   stop-video.sh            stop video, restore wlan0 (managed) + wlan0-ap + hostapd
#   stop-video.sh --keep-ap  stop video processes only (used by start-video.sh)

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
. $BASE/lib.sh

rm -f /var/run/solo-openipc-video.run
# Stop the OSD first: it puts the splash back on fb0 and turns the colour key
# off before anything below draws on fb0.
if [ -s /var/run/solo-openipc-osd.pid ]; then
    p=$(cat /var/run/solo-openipc-osd.pid)
    kill $p 2>/dev/null
    for i in 1 2 3 4 5; do kill -0 $p 2>/dev/null || break; sleep 1; done
    rm -f /var/run/solo-openipc-osd.pid
fi
for f in revert gstwatch gst wfb_rx; do
    pf=/var/run/solo-openipc-$f.pid
    if [ -f $pf ]; then
        # Don't let the revert timer kill the stop-video.sh it started.
        [ "$f" = revert ] && [ "$(cat $pf)" = "$PPID" ] || kill $(cat $pf) 2>/dev/null
        rm -f $pf
    fi
done
killall gst-launch-0.10 wfb_rx dvr_rec 2>/dev/null
# Clear a VPU lock a killed decoder may have left (see lib.sh), so the next
# decoder (ours, or stock hdmiout after a switch back) doesn't hang.
vpu_unlock 5

[ "$1" = "--keep-ap" ] && exit 0

# Put back the screen start-video.sh saved (normally Open Solo's "Please wait
# booting" psplash image). Fall back to the stock 3DR logo from inittab's SPSC.
FBSAVE=/var/run/solo-openipc-fb0.gz
if [ -s $FBSAVE ]; then
    zcat $FBSAVE > /dev/fb0 && rm -f $FBSAVE
elif [ -r /3dr.fb.gz ]; then
    zcat /3dr.fb.gz > /dev/fb0
fi

# Restore the stock network the way /etc/init.d/netinit and hostapd set it up.
iw dev $WLAN_IF set bitrates 2>/dev/null     # clear start-video.sh's rate mask
ip link set $WLAN_IF down
iw dev $WLAN_IF set type managed
if [ ! -e /sys/class/net/wlan0-ap ]; then
    iw phy $WLAN_PHY interface add wlan0-ap type __ap
    ifup wlan0-ap 2>/dev/null || { ip addr add 10.1.1.1/24 dev wlan0-ap; ip link set wlan0-ap up; }
fi
[ -x /etc/init.d/hostapd ] && /etc/init.d/hostapd start

# A re-created wlan0-ap can come back without 10.1.1.1 (ifup thinks it is
# still up), and dnsmasq (interface=wlan0-ap) has to rebind to the new
# interface, or phones get no DHCP lease. Give hostapd a moment, then fix both.
i=0
while [ $i -lt 10 ] && ! pidof hostapd >/dev/null; do i=$((i + 1)); sleep 1; done
sleep 2
ip addr show wlan0-ap 2>/dev/null | grep -q 'inet 10.1.1.1/' || {
    ip addr add 10.1.1.1/24 dev wlan0-ap && echo "re-added 10.1.1.1 to wlan0-ap"; }
ip link set wlan0-ap up
[ -x /etc/init.d/dnsmasq ] && /etc/init.d/dnsmasq restart

# Undo start-video.sh's loopback exemption (all copies), but not for settings mode:
# rc_bridge.py (re)started there (menu Save = settings-mode.sh apply) would connect to
# the stm32 daemon's button / input ports from 10.1.1.1 instead of 127.0.0.1, and
# once camera mode takes 10.1.1.1 away those connections go silently dead: no
# camera button, presets or menu until a restart (2026-12-18).
if command -v iptables >/dev/null && [ ! -e "$SETTINGS_FLAG" ]; then
    while iptables -t nat -D POSTROUTING -o lo -j RETURN 2>/dev/null; do :; done
fi
# Check the AP really beacons (WLE200NX: stock hostapd stalls in its channel scan).
( sh $BASE/ap-watchdog.sh --now ) >/dev/null 2>&1 &
echo "stop-video: AP restored $(date)"
