#!/bin/sh
# /opt/solo-openipc/wifi-card.sh
# Make /etc/hostapd.conf fit the Wi-Fi card that is fitted, so a card can simply be swapped.
#
#   wifi-card.sh                at every boot (boot.sh): corrects the file, and restarts
#                               the SoloLink Wi-Fi if the stock start could not work
#   wifi-card.sh --no-restart   the same, without touching the running Wi-Fi (install.sh)
#
# Why: stock hostapd.conf asks for ht_capab=[TX-STBC][RX-STBC1][LDPC][SHORT-GI-20]. The
# WLE200NX (AR9280) has no LDPC and no SHORT-GI-20, and hostapd then refuses to start:
# no SoloLink Wi-Fi at all. So, going by what the card itself reports:
#   card lacks something in ht_capab   the line is taken out, acs_num_scans=1;
#                                      the file as it was is kept in hostapd.conf.bak-solo-ng
#   card can do all of it again        both lines are put back, the rest stays as it is now
# (Wi-Fi name, password and channel are never changed.) If anything is unclear, e.g. the
# card doesn't answer, nothing is changed; ap-watchdog.sh is still there as the safety net.

R=${SOLO_NG_ROOT:-}      # empty, except in test-package.sh
H=$R/etc/hostapd.conf
SAVED=$H.bak-solo-ng
# A controller corrected by hand before this script existed (2026-12-09).
[ -s $SAVED ] || { [ -s $H.bak-wle200nx ] && SAVED=$H.bak-wle200nx; }

[ -s $H ] || { echo "no $H"; exit 1; }

# "Capabilities: 0x11ce" of the 2.4 GHz band (the first one). At boot the card can be late.
i=0
while :; do
    CAP=$(iw phy phy0 info 2>/dev/null | sed -n 's/^[[:space:]]*Capabilities: \(0x[0-9a-fA-F]*\).*/\1/p' | sed -n 1p)
    [ -n "$CAP" ] && break
    i=$((i + 1)); [ $i -ge 10 ] && { echo "no answer from the Wi-Fi card, nothing changed"; exit 1; }
    sleep 1
done

# True if the card can do every flag in $1 (bits: hostapd's hw_features.c / IEEE 802.11n).
card_can() {
    case "$1" in *"[LDPC]"*)        [ $((CAP & 0x001)) != 0 ] || return 1 ;; esac
    case "$1" in *"[SHORT-GI-20]"*) [ $((CAP & 0x020)) != 0 ] || return 1 ;; esac
    case "$1" in *"[SHORT-GI-40]"*) [ $((CAP & 0x040)) != 0 ] || return 1 ;; esac
    case "$1" in *"[TX-STBC]"*)     [ $((CAP & 0x080)) != 0 ] || return 1 ;; esac
    case "$1" in *"[RX-STBC"*)      [ $((CAP & 0x300)) != 0 ] || return 1 ;; esac
    return 0
}

# New file into place the way configinit expects it: the old one and its checksum in
# hostapd.back first, so a power cut in between is repaired at the next boot.
put_conf() {
    [ -s $H.new ] && grep -q '^ssid=' $H.new && chmod 644 $H.new || { rm -f $H.new; echo "new file not usable, nothing changed"; exit 1; }
    cp $H $R/etc/hostapd.back && md5sum $R/etc/hostapd.back | sed "s|$R/etc|/etc|" > $R/etc/hostapd.back.md5 && sync
    mv $H.new $H && md5sum $H | sed "s|$R/etc|/etc|" > $H.md5 && sync
    rm -f $R/etc/hostapd.back $R/etc/hostapd.back.md5
}

NOW=$(grep '^ht_capab=' $H)
if [ -n "$NOW" ] && ! card_can "$NOW"; then
    cp -p $H $H.bak-solo-ng || { echo "no backup of $H, nothing changed"; exit 1; }
    sed -e '/^ht_capab=/d' -e 's/^acs_num_scans=.*/acs_num_scans=1/' $H > $H.new
    put_conf
    echo "card $CAP can't do $NOW: SoloLink Wi-Fi settings corrected"
    if [ "$1" != --no-restart ]; then
        $R/etc/init.d/hostapd stop >/dev/null 2>&1; sleep 1
        $R/etc/init.d/hostapd start >/dev/null 2>&1
        # As in stop-video.sh: the interface must still have its address.
        [ -n "$R" ] || ip addr show wlan0-ap 2>/dev/null | grep -q 'inet 10.1.1.1/' || \
            ip addr add 10.1.1.1/24 dev wlan0-ap
        echo "SoloLink Wi-Fi started again"
    fi
elif [ -z "$NOW" ] && [ -s $SAVED ]; then
    OLD=$(grep '^ht_capab=' $SAVED | sed -n 1p); ACS=$(grep '^acs_num_scans=' $SAVED | sed -n 1p)
    if [ -n "$OLD" ] && card_can "$OLD"; then
        awk -v h="$OLD" -v a="$ACS" '
            /^acs_num_scans=/ && a != "" { print a; next }
            { print }
            /^ieee80211n=/ && !done { print h; done = 1 }
            END { if (!done) print h }' $H > $H.new
        put_conf
        rm -f $H.bak-solo-ng
        [ -e $H.bak-wle200nx ] && mv $H.bak-wle200nx $H.old-wle200nx      # used up
        # The Wi-Fi runs either way with this card: no restart, full speed from the next start.
        echo "card $CAP can do $OLD: original SoloLink Wi-Fi settings back (from the next start)"
    else
        echo "card $CAP: settings already corrected for it"
    fi
else
    echo "card $CAP: settings fit"
fi
exit 0
