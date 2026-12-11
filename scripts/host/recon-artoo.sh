#!/bin/sh
# Phase 1 recon for the 3DR Solo controller (Artoo).
# STRICTLY READ-ONLY: only reads files, lists, and queries. No writes, no
# service changes, no interface changes. Run from the host, e.g.:
#   ssh root@10.1.1.1 'sh -s' < scripts/host/recon-artoo.sh > recon/artoo-recon.txt
# Wi-Fi passphrases/PSKs are redacted before leaving the device.

exec 2>&1
export PATH=/sbin:/usr/sbin:/bin:/usr/bin:/usr/local/bin:$PATH

sec() { echo; echo "===== $* ====="; }
run() { echo "--- \$ $*"; sh -c "$*"; echo "[rc=$?]"; }
show() { for f in "$@"; do [ -e "$f" ] || continue; echo "--- file: $f"; cat "$f"; done; }
redact() { sed -E 's/((wpa_)?(passphrase|psk|password|wep_key[0-9]*|key)[[:space:]]*=[[:space:]]*).*/\1<REDACTED>/I'; }
showr() { for f in "$@"; do [ -e "$f" ] || continue; echo "--- file (redacted): $f"; redact < "$f"; done; }

sec "IDENTITY / OS"
run "date; uptime"
run "uname -a"
run "hostname"
show /etc/os-release /etc/issue /etc/version /VERSION /STM_VERSION /PIX_VERSION /AT_VERSION /etc/build
run "ls /lib/libc.so* /lib/libc-* /lib/ld-linux* 2>/dev/null"
run "ldd --version 2>&1 | head -n 2"
run "/lib/libc.so.6 2>&1 | head -n 3"
run "python -V; python2 -V; python3 -V"
run "busybox 2>&1 | head -n 2"
run "which gcc cc make opkg ipkg rpm gdb strace iw iwconfig iwlist hostapd wpa_supplicant tcpdump lspci lsusb ethtool socat nc"

sec "CPU / MEMORY / STORAGE"
show /proc/cpuinfo
run "cat /proc/meminfo | head -n 6"
run "free"
run "df -h"
run "mount"
show /proc/mtd /proc/partitions /proc/cmdline
run "ls -la /"
run "ls -la /firmware /log 2>/dev/null"

sec "KERNEL MODULES / DEVICES"
run "lsmod"
run "ls /lib/modules/\$(uname -r)/kernel/drivers/net/wireless 2>/dev/null; find /lib/modules/\$(uname -r) -name '*ath*' -o -name 'mac80211*' -o -name 'cfg80211*' 2>/dev/null"
run "lspci -k 2>/dev/null || lspci"
run "ls -l /sys/bus/pci/devices/ 2>/dev/null; for d in /sys/bus/pci/devices/*; do echo \$d \$(cat \$d/vendor \$d/device 2>/dev/null) \$(readlink \$d/driver); done"
run "lsusb 2>/dev/null"
run "ls -l /dev/ttymxc* /dev/video* /dev/fb* /dev/mxc* /dev/galcore /dev/ipu* 2>/dev/null"
run "cat /sys/class/graphics/fb0/modes /sys/class/graphics/fb0/mode /sys/class/graphics/fb0/name 2>/dev/null"
run "dmesg | grep -iE 'ath|wlan|pci|phy|vpu|hdmi|mxc_v4l|fb|ttymxc|firmware' | tail -n 150"

sec "NETWORK INTERFACES"
run "ifconfig -a"
run "ip addr 2>/dev/null; ip route 2>/dev/null || route -n"
run "for n in /sys/class/net/*; do echo \$(basename \$n) driver=\$(basename \$(readlink \$n/device/driver) 2>/dev/null) phy=\$(cat \$n/phy80211/name 2>/dev/null); done"
run "iw dev"
run "iw reg get"
run "iw list"
run "iwconfig 2>/dev/null"
run "cat /proc/net/wireless"

sec "PROCESSES / SERVICES"
run "ps w 2>/dev/null || ps -ef"
run "top -b -n 1 | head -n 40"
run "netstat -anp 2>/dev/null || netstat -an"
run "ls -l /proc/[0-9]*/fd 2>/dev/null | grep -E 'ttymxc|wlan|video|fb' ; for p in /proc/[0-9]*; do for fd in \$p/fd/*; do l=\$(readlink \$fd 2>/dev/null); case \"\$l\" in *ttymxc*|*video*|*fb[0-9]*|*vpu*) echo \"\$(basename \$p) \$(cat \$p/comm 2>/dev/null) -> \$l\";; esac; done; done"
show /etc/inittab
run "ls -la /etc/init.d /etc/rc*.d 2>/dev/null"
run "ls -la /etc/default 2>/dev/null"

sec "SOLO / ARTOO CONFIG"
showr /etc/sololink.orig /etc/sololink.conf /etc/hostapd.conf /etc/hostapd.orig /etc/wpa_supplicant.conf /etc/wpa_supplicant.orig
show /etc/network/interfaces /etc/udhcpd.conf /etc/resolv.conf /etc/hosts
run "ls -la /usr/bin | grep -iE 'solo|artoo|stm|video|shot|pixrc|telem|tlog|rssi|app_server|button|hostapd|wfb' "
run "ls -la /usr/bin/*.py /usr/local/bin 2>/dev/null"
run "ls -la /opt /home/root /mnt /data 2>/dev/null"
run "ls -la /etc/*.conf /etc/*.orig 2>/dev/null"

sec "GSTREAMER / VPU"
run "ls /usr/lib/gstreamer-0.10 /usr/lib/gstreamer-1.0 2>/dev/null"
run "gst-inspect-0.10 --version; gst-inspect-1.0 --version"
run "gst-inspect-0.10 2>/dev/null | grep -iE 'vpu|mfw|imx|v4l|ipu|rtp|udp|h264|fb|video'"
run "gst-inspect-1.0 2>/dev/null | grep -iE 'vpu|mfw|imx|v4l|ipu|rtp|udp|h264|fb|video'"
run "for e in vpudec mfw_vpudecoder mfw_v4lsink imxvpudec imxv4l2sink imxipuvideosink rtph264depay udpsrc h264parse; do echo \"## \$e\"; gst-inspect-0.10 \$e 2>/dev/null | head -n 40 || true; gst-inspect-1.0 \$e 2>/dev/null | head -n 40 || true; done"
run "ls /usr/lib | grep -iE 'vpu|ipu|gal|g2d|sodium|pcap|ssl|crypto'"
run "ls /lib/firmware /lib/firmware/vpu 2>/dev/null"

sec "PACKAGES"
run "opkg list-installed 2>/dev/null | head -n 400"

sec "DONE"
date
