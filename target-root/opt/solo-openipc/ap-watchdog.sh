#!/bin/sh
# /opt/solo-openipc/ap-watchdog.sh
# Make sure the SoloLink AP is really beaconing, whatever Wi-Fi card is fitted.
#
#   ap-watchdog.sh          at boot (from boot.sh): wait for the stock hostapd first
#   ap-watchdog.sh --now    after stop-video.sh restored the AP: shorter wait
#
# Why: with the Compex WLE200NX (AR9280) the stock hostapd start never finishes its
# automatic channel scan (channel=0 / ACS, which /etc/init.d/hostapd forces back on
# every start via hostapdconfig.py --channel). So no SSID appears. If the AP is not
# beaconing after the wait, this logs everything needed to see why
# (LOG_DIR/hostapd-debug.log), then starts hostapd itself from a copy of
# /etc/hostapd.conf in /var/run with a fixed channel and no ACS. /etc is not edited.

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
LOG=${LOG_DIR:-/log/solo-openipc}/hostapd-debug.log
CONF=/var/run/solo-openipc-hostapd.conf
AP_IF=wlan0-ap
FIX_CHANNEL=${AP_FALLBACK_CHANNEL:-6}
mkdir -p ${LOG_DIR:-/log/solo-openipc}

beaconing() { iw dev $AP_IF info 2>/dev/null | grep -q 'ssid '; }

WAIT=45
[ "$1" = --now ] && WAIT=15
i=0
while [ $i -lt $WAIT ]; do
    beaconing && exit 0
    # Solo-NG / camera mode took the card on purpose: nothing to do.
    [ -e /var/run/solo-openipc-video.run ] && exit 0
    i=$((i + 1)); sleep 1
done
[ -e /var/run/solo-openipc-video.run ] && exit 0

{
    echo "=== ap-watchdog $* $(date): AP not beaconing after ${WAIT} s"
    echo "--- iw dev"; iw dev
    echo "--- hostapd pids: $(pidof hostapd)"
    echo "--- /etc/hostapd.conf"; grep -E '^(ssid|hw_mode|channel|chanlist|acs_num_scans|ht_capab|country_code|ieee80211n)=' /etc/hostapd.conf
    echo "--- iw phy (bands, 2.4 GHz channels)"; iw phy phy0 info | grep -E 'Band|MHz|Capabilities|HT20|disabled' | head -n 40
    echo "--- dmesg"; dmesg | tail -n 40
    echo "--- hostapd -dd /etc/hostapd.conf (15 s)"
} >> $LOG 2>&1

# The stock daemon (stuck in ACS or dead): stop it and capture a debug run.
killall hostapd 2>/dev/null; sleep 1
hostapd -dd /etc/hostapd.conf >> $LOG 2>&1 &
DBG=$!
sleep 15
kill $DBG 2>/dev/null; sleep 1; killall hostapd 2>/dev/null; sleep 1

# Fallback: fixed channel, no ACS, no extra HT flags (AR9280 lacks SHORT-GI-20 / TX-STBC / LDPC).
sed -e "s/^channel=.*/channel=$FIX_CHANNEL/" \
    -e '/^ht_capab=/d' \
    -e '/^chanlist=/d' -e '/^acs_num_scans=/d' /etc/hostapd.conf > $CONF
[ -e /sys/class/net/$AP_IF ] || iw phy ${WLAN_PHY:-phy0} interface add $AP_IF type __ap
ip addr show $AP_IF 2>/dev/null | grep -q 'inet 10.1.1.1/' || ip addr add 10.1.1.1/24 dev $AP_IF
ip link set $AP_IF up
echo "--- fallback: hostapd -B $CONF (channel $FIX_CHANNEL)" >> $LOG
hostapd -B $CONF >> $LOG 2>&1
sleep 3
[ -x /etc/init.d/dnsmasq ] && /etc/init.d/dnsmasq restart >/dev/null 2>&1
if beaconing; then
    echo "fallback AP is up: $(iw dev $AP_IF info | grep -E 'ssid|channel' | tr '\n' ' ')" >> $LOG
else
    echo "fallback AP FAILED" >> $LOG
fi
