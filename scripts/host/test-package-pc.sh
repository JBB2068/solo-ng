#!/bin/sh
# test-package-pc.sh [PACKAGE.tar.gz]   (WSL or Linux, as root, from the repo root)
# Runs scripts/target/test-package.sh on this PC: in a throwaway copy of the file system that
# is made to look like an Open Solo 4 controller. Nothing on the PC changes.
# Can't be checked here (no ARM, no Python 2.7): that wfb_keygen runs, and that the Python files
# parse. Both are reported as "skip" and are checked when it runs on a controller.
[ "$(id -u)" = 0 ] || { echo "run it as root"; exit 1; }
PKG=${1:-$(ls -t build/out/package/solo-ng-controller-*.tar.gz | head -n 1)}
[ -s "$PKG" ] || { echo "no package"; exit 1; }
if [ "$IN_COPY" != 1 ]; then
    PKG=$(readlink -f "$PKG"); export PKG
    exec unshare -m env IN_COPY=1 PKG="$PKG" sh "$0" "$PKG"
fi
W=$(mktemp -d); mount --make-rprivate /; mount -t tmpfs tmpfs $W
mkdir $W/in $W/up $W/work $W/new; tar xzf "$PKG" -C $W/in; cp -r scripts/target $W/in/t
mount -t overlay overlay -o lowerdir=/,upperdir=$W/up,workdir=$W/work $W/new || exit 1
N=$W/new; mount -t tmpfs tmpfs $N/tmp; mount -t proc proc $N/proc; mount --bind /dev $N/dev
mkdir -p $N/log $N/opt/solo-openipc $N/etc/init.d; cp -r $W/in $N/log/in
find $N/log/in/t -type f -name '*.sh' -exec sed -i 's/\r$//' {} +
printf '4.0.0\ncontroller\n' > $N/VERSION
echo picture | gzip > $N/3dr.fb.gz
printf '#!/bin/sh\necho start\nexit 0\n' > $N/etc/rc.local
printf 'id:3:initdefault:\nTOP:345:respawn:proc_top /log/3dr-top.log\nRCTX:345:respawn:stm32\nPAIR:345:respawn:pair_server.py\nHDMI:4:respawn:hdmiout\nTLM:4:respawn:telem_ctrl\nTLG:4:respawn:tlog\n' > $N/etc/inittab
printf 'ssid=SoloLink_X\nacs_num_scans=5\nieee80211n=1\nht_capab=[TX-STBC][RX-STBC1][LDPC][SHORT-GI-20]\n' > $N/etc/hostapd.orig
K=$(strings $W/in/solo-ng-controller/files/lib/tun.ko | sed -n 's/^vermagic=\([^ ]*\).*/\1/p')
cat > $N/usr/local/bin/uname <<EOF
#!/bin/sh
[ "\$1" = -r ] && echo $K || /usr/bin/uname "\$@"
EOF
cat > $N/usr/local/bin/python <<'EOF'
#!/bin/sh
case "$1 $2" in
"-c import sys; print"*) echo 2.7 ;;
"-c import random"*) exec python3 "$@" ;;
"-c "*"import ast"*) exit 0 ;;
*) exec python3 -B "$@" ;;
esac
EOF
chmod 755 $N/usr/local/bin/uname $N/usr/local/bin/python
PATH=/usr/local/bin:$PATH chroot $N sh /log/in/t/test-package.sh /log/in/solo-ng-controller > $W/out 2>&1
sed -e 's/^FAIL  wfb_rx and hdmi_osd run$/skip  wfb_rx and hdmi_osd run (ARM programs)/' \
    -e 's/^ok    python parses$/skip  python parses (no Python 2.7 here)/' -e '/^PASS$/d; /^FAILED$/d' $W/out | tee $W/shown
BAD=$(grep -c '^FAIL' $W/shown); echo "$(grep -c '^ok' $W/shown) ok, $BAD failed, $(grep -c '^skip' $W/shown) skipped"
[ "$BAD" = 0 ] && grep -q '^ok    real system untouched' $W/shown
