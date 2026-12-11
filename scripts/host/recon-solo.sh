#!/bin/sh
# Copter-side recon for the 3DR Solo (i.MX6, Open Solo 4).
# STRICTLY READ-ONLY: only reads files, lists, and queries. No writes, no
# service changes, no interface changes. Run from the host with
#   scripts\host\run-recon-solo.cmd
# Wi-Fi passphrases/PSKs are redacted before leaving the device.

exec 2>&1
export PATH=/sbin:/usr/sbin:/bin:/usr/bin:/usr/local/bin:$PATH

sec() { echo; echo "===== $* ====="; }
run() { echo "--- \$ $*"; sh -c "$*"; echo "[rc=$?]"; }
show() { for f in "$@"; do [ -e "$f" ] || continue; echo "--- file: $f"; cat "$f"; done; }
redact() { sed -r 's/((wpa_)?(passphrase|psk|password|wep_key[0-9]*|key)[[:space:]]*=[[:space:]]*).*/\1<REDACTED>/I'; }
showr() { for f in "$@"; do [ -e "$f" ] || continue; echo "--- file (redacted): $f"; redact < "$f"; done; }

sec "IDENTITY / OS"
run "date; uptime"
run "uname -a"
run "hostname"
show /etc/os-release /etc/issue /etc/version /VERSION /PIX_VERSION /etc/build
run "ls /lib/libc.so* /lib/libc-* /lib/ld-linux* 2>/dev/null"
run "/lib/libc.so.6 2>&1 | head -n 3"
run "python -V; python3 -V"
run "busybox 2>&1 | head -n 2"
run "which iw iwconfig hostapd wpa_supplicant tcpdump lspci iptables socat nc gst-launch-0.10 gst-launch-1.0 ldd sha256sum md5sum"
run "python -c 'import serial; print serial.VERSION' ; python -c 'import pymavlink; print pymavlink.__file__'"

sec "CPU / MEMORY / STORAGE"
show /proc/cpuinfo
run "free"
run "df -h"
run "mount"
show /proc/mtd /proc/partitions /proc/cmdline
run "ls -la / /log /opt 2>/dev/null"

sec "KERNEL MODULES / WIRELESS"
run "lsmod"
run "find /lib/modules/\$(uname -r) -name '*ath*' -o -name 'mac80211*' -o -name 'cfg80211*' 2>/dev/null"
run "lspci -k 2>/dev/null || lspci"
run "for d in /sys/bus/pci/devices/*; do echo \$d \$(cat \$d/vendor \$d/device 2>/dev/null) \$(readlink \$d/driver); done"
run "lsusb 2>/dev/null"
run "ifconfig -a"
run "ip route 2>/dev/null || route -n"
run "for n in /sys/class/net/*; do echo \$(basename \$n) driver=\$(basename \$(readlink \$n/device/driver) 2>/dev/null) phy=\$(cat \$n/phy80211/name 2>/dev/null); done"
run "iw dev"
run "iw reg get"
run "iw list"
run "iptables -t nat -S 2>/dev/null; iptables -S 2>/dev/null"
run "dmesg | grep -iE 'ath|wlan|phy|vpu|hdmi|v4l|ttymxc|firmware|adv7|tc358|csi' | tail -n 120"

sec "SERIAL / VIDEO DEVICES"
run "ls -l /dev/ttymxc* /dev/ttyUSB* /dev/ttyACM* /dev/video* /dev/mxc* /dev/fb* 2>/dev/null"
run "for p in /proc/[0-9]*; do for fd in \$p/fd/*; do l=\$(readlink \$fd 2>/dev/null); case \"\$l\" in *tty*|*video*|*vpu*|*mxc*) echo \"\$(basename \$p) \$(cat \$p/comm 2>/dev/null) -> \$l\";; esac; done; done"
run "stty -F /dev/ttymxc1 2>/dev/null; stty -F /dev/ttymxc2 2>/dev/null"

sec "PROCESSES / SERVICES"
run "ps w 2>/dev/null || ps -ef"
run "top -b -n 1 | head -n 30"
run "netstat -anp 2>/dev/null || netstat -an"
show /etc/inittab
run "ls -la /etc/init.d /etc/rc5.d /etc/rc4.d /etc/rc3.d 2>/dev/null"
show /etc/rc.local

sec "SOLO CONFIG"
showr /etc/sololink.orig /etc/sololink.conf /etc/hostapd.conf /etc/wpa_supplicant.conf /etc/wpa_supplicant.orig
show /etc/network/interfaces /etc/resolv.conf /etc/hosts /var/run/solo.ip
run "ls -la /usr/bin | grep -iE 'solo|video|vid|shot|pixrc|telem|tlog|rssi|app_server|hdmi|gopro|stream|wfb|mav|rc_'"
run "ls -la /usr/bin/*.py /usr/bin/*.sh /usr/local/bin 2>/dev/null"
run "ls -la /log | head -n 60"

sec "VIDEO PIPELINE"
run "for f in /usr/bin/video_send.sh /usr/bin/vidlaunch /usr/bin/vid_send.sh /usr/bin/hdmi*.sh; do [ -f \$f ] && { echo \"## \$f\"; strings \$f | head -n 80; }; done"
run "for p in \$(ps | grep -iE 'vid|gst|hdmi|stream' | grep -v grep | awk '{print \$1}'); do echo \"## \$p\"; tr '\\0' ' ' < /proc/\$p/cmdline; echo; done"
run "gst-inspect-0.10 --version; gst-inspect-0.10 2>/dev/null | grep -iE 'vpu|mfw|imx|v4l|ipu|rtp|udp|h264|enc|src'"
run "for e in vpuenc mfw_vpuencoder mfw_v4lsrc imxv4l2src v4l2src rtph264pay udpsink; do echo \"## \$e\"; gst-inspect-0.10 \$e 2>/dev/null | head -n 60; done"

sec "TELEMETRY / RC"
run "for f in /usr/bin/telem_forwarder /usr/bin/pixrc /usr/bin/stm32; do ls -la \$f 2>/dev/null; done"
run "for p in \$(ps | grep -iE 'telem|pixrc|rc|mav|tlog|shot' | grep -v grep | awk '{print \$1}'); do echo \"## \$p\"; tr '\\0' ' ' < /proc/\$p/cmdline; echo; done"

sec "PACKAGES"
run "opkg list-installed 2>/dev/null | head -n 400"

sec "DONE"
date
