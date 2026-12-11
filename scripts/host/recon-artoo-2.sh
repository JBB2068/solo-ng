#!/bin/sh
# Phase 1 recon, pass 2 (read-only). BusyBox sed has no -E, so use -r.
exec 2>&1
redact() { sed -r 's/((wpa_)?(passphrase|psk|password|wep_key[0-9]*)[[:space:]]*=[[:space:]]*).*/\1<REDACTED>/I'; }
sec() { echo; echo "===== $* ====="; }

sec "sololink.conf (non-comment, redacted)"
grep -v '^[[:space:]]*#' /etc/sololink.conf | grep -v '^[[:space:]]*$' | redact
sec "hostapd.conf (non-comment, redacted)"
grep -v '^[[:space:]]*#' /etc/hostapd.conf | grep -v '^[[:space:]]*$' | redact
sec "wpa_supplicant.conf (redacted)"
redact < /etc/wpa_supplicant.conf
sec "diff .orig vs live"
for f in sololink hostapd wpa_supplicant; do cmp -s /etc/$f.conf /etc/$f.orig && echo "$f: identical" || echo "$f: differs"; done
for f in /usr/bin/video_recv.sh /usr/bin/video_send.sh /etc/init.d/rc_mxc.S /etc/init.d/hostapd /etc/init.d/networking /etc/init.d/netinit /etc/init.d/rc.local /usr/bin/stm32_defs.py /usr/bin/rc_ipc.py /usr/bin/rc_pkt.py /usr/bin/rc_cli.py /usr/bin/btn_msg.py /usr/bin/rssi_send.py /log/3dr-pairing.conf /firmware/cfg/* ; do
  [ -f "$f" ] || continue; sec "file: $f"; redact < "$f"
done
sec "runlevel / rc3.d / rc4.d / rc5.d"
runlevel 2>/dev/null; ls -l /etc/rc3.d /etc/rc4.d /etc/rc5.d
sec "firmware dirs"
ls -la /firmware/cfg /firmware/loaded /log/updates
sec "3dr-solo.log tail"
tail -n 60 /log/3dr-solo.log
sec "3dr-stm32.log tail"
tail -n 40 /log/3dr-stm32.log
sec "iw phy0 channels (all bands)"
iw phy phy0 info | grep -E 'Band|MHz'
sec "kernel config hints"
ls /proc/config.gz 2>/dev/null && zcat /proc/config.gz | grep -E 'ATH9K|MAC80211|CFG80211|NL80211|PACKET|TUN|VFP|NEON|HIGH_RES'
sec "ldconfig / loader"
ls -l /lib/ld-linux-armhf.so.3 /lib/libpthread* /lib/librt* /usr/lib/libpcap* /usr/lib/libsodium* 2>/dev/null
readelf -h /bin/busybox 2>/dev/null | grep -E 'Flags|Machine'
sec "end"
