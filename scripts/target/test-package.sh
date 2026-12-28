#!/bin/sh
# test-package.sh PACKAGE_DIR [SETTINGS]   (on a controller, with fixtures/ next to it)
# Installs, updates and removes the package in a throwaway folder that stands in for "/".
# The real system is only read. Exit 0 = all passed.
P=$(cd "$1" && pwd); SET=$2; FIX=$(cd "$(dirname "$0")/fixtures" && pwd) || exit 1
R=/log/solo-ng-pkgtest; export SOLO_NG_ROOT=$R
F=0
ok() { if eval "$2"; then echo "ok    $1"; else echo "FAIL  $1"; F=1; fi; }
real() { md5sum /etc/inittab /etc/rc.local /etc/hostapd.* /3dr.fb.gz $(find /opt/solo-openipc -type f ! -name '*.pyc'); readlink /usr/bin/psplash; }
fresh() {
    rm -rf $R; mkdir -p $R/etc $R/usr/bin $R/var/run $R/log $R/tmp
    mkdir -p $R/firmware/loaded; echo OpenSolo-4.0.0 > $R/STM_VERSION    # stock screen firmware
    cp /VERSION $R/; cp /3dr.fb.gz.bak $R/3dr.fb.gz 2>/dev/null || cp /3dr.fb.gz $R/
    cp /etc/inittab.solo-openipc.bak $R/etc/inittab 2>/dev/null || cp /etc/inittab $R/etc/
    cp /etc/rc.local.solo-openipc.bak $R/etc/rc.local 2>/dev/null || grep -v '# solo-openipc$' /etc/rc.local > $R/etc/rc.local
    sed 's/^ssid=.*/ssid=SoloLink_TEST/' /etc/hostapd.orig > $R/etc/hostapd.conf
    cp $R/etc/hostapd.conf $R/tmp/hostapd.stock
    # Stand-ins: "iw" answers as the card named in tmp/card, init.d/hostapd only notes the call.
    mkdir -p $R/tmp/bin $R/etc/init.d; card stock-card
    printf '#!/bin/sh\ncat %s 2>/dev/null\n' $R/tmp/card > $R/tmp/bin/iw
    printf '#!/bin/sh\necho $1 >> %s\n' $R/tmp/calls > $R/etc/init.d/hostapd
    chmod 755 $R/tmp/bin/iw $R/etc/init.d/hostapd
    ln -s /usr/bin/psplash-default $R/usr/bin/psplash
    (cd $R && md5sum etc/inittab etc/rc.local etc/hostapd.conf 3dr.fb.gz) > $R/tmp/stock.md5
}
card() { rm -f $R/tmp/card $R/tmp/calls; [ "$1" = none ] || cp $FIX/iw-$1.txt $R/tmp/card; }
boot() { sh $B/wifi-card.sh > $R/tmp/out 2>&1; }      # what boot.sh runs at every start
H=$R/etc/hostapd.conf
same_but_ht() { grep -vE '^(ht_capab|acs_num_scans)=' $H | cmp -s - $R/tmp/rest; }
# Same lines as the stock file; a line put back may stand elsewhere (hostapd doesn't mind).
stock_conf() { sed 's/RENAMED/TEST/' $H | sort > $R/tmp/a; sort $R/tmp/hostapd.stock | cmp -s - $R/tmp/a; }
md5good() { [ "$(cut -d' ' -f1 $H.md5)" = "$(md5sum < $H | cut -d' ' -f1)" ] && grep -q '  /etc/hostapd.conf$' $H.md5; }
corrected() { ! grep -q '^ht_capab=' $H && grep -q '^acs_num_scans=1$' $H && same_but_ht && md5good && [ ! -e $R/etc/hostapd.back ]; }
inst() { sh $P/install.sh "$@" > $R/tmp/out 2>&1; }
val() { (. $R/opt/solo-openipc/etc/openipc.conf; eval "echo \"\$$1\""); }
REAL0=$(real | md5sum)
export PATH=$R/tmp/bin:$PATH
for i in 1 2; do dd if=/dev/urandom of=/tmp/pk$i bs=64 count=1 2>/dev/null; done

fresh
inst --check; ok "check only: passes" "[ $? = 0 ]"; ok "check only: nothing installed" "[ ! -e $R/opt/solo-openipc ]"
inst --gs-key /tmp/pk1 --drone-key /tmp/pk2 --splash; rc=$?
ok "clean install" "[ $rc = 0 ]"; [ $rc = 0 ] || cat $R/tmp/out
B=$R/opt/solo-openipc
LID=$(val LINK_ID); ok "a link ID of its own" "[ $LID != 7669206 ] && [ $LID -ge 1 ] && [ $LID -le 16777215 ]"
ok "all package files there and unchanged" "(cd $P && grep -v 'files/etc/openipc.conf$' MANIFEST.md5 | grep ' files/' | sed 's| files/| |') > /tmp/pm && (cd $B && md5sum -c /tmp/pm >/dev/null 2>&1)"
ok "programs executable" "[ -x $B/boot.sh ] && [ -x $B/bin/wfb_rx ] && [ -x $B/bin/rc_bridge.py ] && [ -x $B/web/settings_server.py ]"
ok "keys in place, private" "cmp -s /tmp/pk1 $B/keys/gs.key && cmp -s /tmp/pk2 $B/keys/drone.key && [ \"$(ls -l $B/keys/gs.key | cut -c1-10)\" = -rw------- ]"
ok "starts at boot, real path" "grep -q '^\[ -x /opt/solo-openipc/boot.sh \] && /opt/solo-openipc/boot.sh' $R/etc/rc.local && tail -n 1 $R/etc/rc.local | grep -q '^exit 0'"
# $1: the file it came from. Only the RCTX and TLM lines differ, and only by the ulimit wrapper.
tab_ok() { [ "$(grep -c "ulimit -s 512; exec" $R/etc/inittab)" = 2 ] && grep -q "^RCTX:345:respawn:/bin/sh -c 'ulimit -s 512; exec stm32'\$" $R/etc/inittab && grep -q "^TLM:4:respawn:/bin/sh -c 'ulimit -s 512; exec telem_ctrl'\$" $R/etc/inittab &&
    [ "$(grep -v -E '^(RCTX|TLM):' $R/etc/inittab | md5sum)" = "$(grep -v -E '^(RCTX|TLM):' ${1:-$R/etc/inittab.solo-openipc.bak} | md5sum)" ] &&
    plain $R/etc/inittab > $R/tmp/t1; plain ${1:-$R/etc/inittab.solo-openipc.bak} | cmp -s - $R/tmp/t1; }
plain() { sed -e "s#/bin/sh -c 'ulimit -s 512; exec \(.*\)'#\1#" -e "s#/bin/sh -c 'export MALLOC_ARENA_MAX=1; exec \(.*\)'#\1#" $1; }
ok "inittab: small stacks for stm32 and telem_ctrl, HDMI line as it was, otherwise stock" "tab_ok && grep -q '^HDMI:4:respawn:hdmiout\$' $R/etc/inittab"
cp $R/etc/inittab $R/tmp/tab; sed -i 's/^RCTX.*/#&/g' $R/etc/inittab; grep -q '^#RCTX' $R/etc/inittab; rc=$?; sed -i 's/.\(RCTX*.\)/\1/g' $R/etc/inittab
ok "inittab: the stock stick calibration's edits come out even" "[ $rc = 0 ] && cmp -s $R/etc/inittab $R/tmp/tab"
ok "boot picture" "cmp -s $R/3dr.fb.gz $B/share/solo-ng.fb.gz && [ \$(readlink $R/usr/bin/psplash) = /opt/solo-openipc/bin/psplash-openipc ]"
ok "scripts parse" "for s in \$(find $B -name '*.sh'); do sh -n \$s || exit 1; done"
ok "python parses" "python -c \"
import ast, os
for d, s, fs in os.walk('$B'):
    for f in fs:
        if f.endswith('.py'): ast.parse(open(os.path.join(d, f)).read(), f)\""
ok "wfb_rx and hdmi_osd run" "$B/bin/wfb_rx -h 2>&1 | grep -qi usage; (cd $R/tmp && $B/bin/wfb_keygen >/dev/null 2>&1 && [ -s gs.key ]) && [ -x $B/bin/hdmi_osd ]"
ok "tun.ko is for this kernel" "strings $B/lib/tun.ko 2>/dev/null | grep -q \"vermagic=\$(uname -r)\""

sed -i -e 's/^CHANNEL=[0-9]*/CHANNEL=6/' -e 's/^RC_REVERSE=""/RC_REVERSE="2 4"/' $B/etc/openipc.conf; echo 'MY_OWN=a b' >> $B/etc/openipc.conf
inst; ok "update" "[ $? = 0 ]"
ok "update keeps the link ID" "[ \$(val LINK_ID) = $LID ]"
ok "update keeps settings" "[ \"\$(val CHANNEL)\" = 6 ] && [ \"\$(val RC_REVERSE)\" = '2 4' ] && [ \"\$(val MY_OWN)\" = 'a b' ]"
ok "update keeps keys" "cmp -s /tmp/pk1 $B/keys/gs.key"
ok "update made a backup" "ls $R/log/solo-openipc-backup/*.tar.gz >/dev/null 2>&1"
ok "update leaves inittab right" "tab_ok"
ok "one start-up line only" "[ \$(grep -c '# solo-openipc$' $R/etc/rc.local) = 1 ]"
inst --gs-key /tmp/pk2; ok "new key, old one kept" "cmp -s /tmp/pk2 $B/keys/gs.key && cmp -s /tmp/pk1 $B/keys/old-*/gs.key"
if [ -n "$SET" ]; then
    inst --conf $SET; ok "settings from another controller" "[ $? = 0 ]"; [ $F = 0 ] || cat $R/tmp/out
    python - "$SET" $B/etc/openipc.conf "$P" <<'EOF'
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[3])
import merge_conf as m
a, b = [dict((k, v) for k, v, c, l in m.parse(p) if k) for p in sys.argv[1:3]]
bad = [k for k in a if a[k] != b.get(k) and k not in ("BOOT_MODE", "BOOT_VIDEO")]
print "%s  every one of its %d values taken over %s" % ("FAIL" if bad else "ok  ", len(a), bad or "")
EOF
    ok "no shell errors in the settings" "[ -z \"\$(sh $B/etc/openipc.conf 2>&1)\" ]"
fi
touch $R/var/run/solo-openipc-ng; inst; ok "refused in WFB-NG mode" "[ $? != 0 ]"
mkdir -p $R/var/run; touch $R/var/run/solo-openipc-settings; echo veh_armed=1 > $R/var/run/solo-openipc-rc.status
inst; ok "settings mode, vehicle armed: refused" "[ $? != 0 ]"
echo veh_armed=0 > $R/var/run/solo-openipc-rc.status
inst; ok "settings mode (link paused): installs" "[ $? = 0 ]"
rm -f $R/var/run/solo-openipc-settings $R/var/run/solo-openipc-rc.status
sh $B/uninstall.sh >/dev/null 2>&1; ok "uninstall refused in WFB-NG mode" "[ $? != 0 ] && [ -d $B ]"; rm $R/var/run/solo-openipc-ng

# Wi-Fi card swaps (wifi-card.sh)
grep -vE '^(ht_capab|acs_num_scans)=' $H > $R/tmp/rest
ok "stock card: Wi-Fi settings untouched by install" "cmp -s $H $R/tmp/hostapd.stock && [ ! -e $H.bak-solo-ng ]"
boot; ok "stock card: start changes nothing" "cmp -s $H $R/tmp/hostapd.stock && [ ! -e $R/tmp/calls ]"
card wle200nx; boot; ok "swap to dual-band: corrected at the first start" "corrected && cmp -s $H.bak-solo-ng $R/tmp/hostapd.stock"
ok "swap to dual-band: Wi-Fi started again" "[ \"\$(tr '\n' ' ' < $R/tmp/calls)\" = 'stop start ' ]"
m=$(md5sum < $H); rm -f $R/tmp/calls; boot; ok "dual-band: next start changes nothing" "[ \"\$(md5sum < $H)\" = \"$m\" ] && [ ! -e $R/tmp/calls ]"
sed -i 's/^ssid=.*/ssid=SoloLink_RENAMED/' $H
card none; boot; ok "card doesn't answer: nothing changed" "grep -q RENAMED $H && ! grep -q '^ht_capab=' $H && [ ! -e $R/tmp/calls ]"
card stock-card; boot; ok "swap back to stock: original settings, new name kept" "stock_conf && grep -q RENAMED $H && md5good && [ ! -e $H.bak-solo-ng ]"
sed -i 's/RENAMED/TEST/' $H
# A controller corrected by hand, as Jon's was on 2026-12-09
cp $H $H.bak-wle200nx; sed -i -e '/^ht_capab=/d' -e 's/^acs_num_scans=.*/acs_num_scans=1/' $H
card wle200nx; boot; ok "corrected by hand, dual-band: left alone" "! grep -q '^ht_capab=' $H && [ ! -e $R/tmp/calls ]"
card stock-card; boot; ok "corrected by hand, stock card: original settings" "stock_conf && md5good"; rm -f $H.old-wle200nx
card wle200nx; inst; ok "install with dual-band: corrected, Wi-Fi not restarted" "corrected && [ ! -e $R/tmp/calls ]"
cp -r $R/opt $R/tmp/opt2; cp $R/etc/rc.local $R/tmp/rc2
sh $B/uninstall.sh > $R/tmp/out 2>&1; ok "uninstall with dual-band: Wi-Fi stays usable" "[ ! -e $B ] && corrected && grep -q 'BEFORE a card swap' $R/tmp/out"
rm -rf $R/opt; mv $R/tmp/opt2 $R/opt; cp $R/tmp/rc2 $R/etc/rc.local; card stock-card
sh $B/uninstall.sh > $R/tmp/out 2>&1; ok "uninstall" "[ $? = 0 ] && [ ! -e $B ]"
ok "system files as before the install" "(cd $R && sed '/hostapd/d' tmp/stock.md5 | md5sum -c >/dev/null 2>&1) && [ \$(readlink $R/usr/bin/psplash) = /usr/bin/psplash-default ]"
ok "Wi-Fi settings as before" "stock_conf"

# An Open Solo update deletes /etc/inittab: the image's own shows again. $1: built = with the lines
# Open Solo 4.1.0 has itself (small stacks, MALLOC_ARENA_MAX=1 for hdmiout), else as in 4.0.0
image_tab() {
    mkdir -p $R/mnt/rootfs.ro/etc; plain $R/etc/inittab > $R/tmp/t2
    if [ "$1" = built ]; then sed -e "s#^\(RCTX:345\|TLM:4\):respawn:\([a-z0-9_]*\)\$#\1:respawn:/bin/sh -c 'ulimit -s 512; exec \2'#" \
        -e "s#^HDMI:4:respawn:hdmiout\$#HDMI:4:respawn:/bin/sh -c 'export MALLOC_ARENA_MAX=1; exec hdmiout'#" $R/tmp/t2; else cat $R/tmp/t2; fi > $R/mnt/rootfs.ro/etc/inittab
    echo "#image $1" >> $R/mnt/rootfs.ro/etc/inittab; cp $R/mnt/rootfs.ro/etc/inittab $R/etc/inittab
}
bootdef() { sh $B/install-boot-default.sh "$@" > $R/tmp/out 2>&1; }
same_file() { [ "$(ls -i $R/etc/inittab)" = "$1" ] && cmp -s $R/etc/inittab $2; }     # inode: not even rewritten
IMGT=$R/mnt/rootfs.ro/etc/inittab
fresh; inst; image_tab old
bootdef --check; ok "Open Solo 4.0.0 update: --check says what is missing" "grep -q '^HDMI: stock (Solo-NG leaves it)' $R/tmp/out && [ \$(grep -c 'MISSING' $R/tmp/out) = 2 ]"
bootdef --repair; ok "Open Solo 4.0.0 update: the two lines put back at the next start" "[ $? = 0 ] && tab_ok $IMGT && grep -q 'memory settings of RCTX TLM were gone' $R/tmp/out"
cp $R/etc/inittab $R/tmp/rep; i=$(ls -i $R/etc/inittab); bootdef --repair; ok "Open Solo 4.0.0 update: then nothing more to do" "[ $? = 0 ] && [ ! -s $R/tmp/out ] && same_file '$i' $R/tmp/rep"
bootdef --check; ok "Open Solo 4.0.0 update: --check tells whose lines they are" "[ \$(grep -c 'set by Solo-NG' $R/tmp/out) = 2 ] && ! grep -q -e MISSING -e 'built into' $R/tmp/out"
bootdef --undo; ok "Open Solo 4.0.0 update: --undo gives the image's file back, byte for byte" "[ $? = 0 ] && cmp -s $R/etc/inittab $IMGT && ! grep -q '# solo-openipc$' $R/etc/rc.local"
fresh; cp $R/etc/inittab $R/tmp/orig; inst; bootdef --undo
ok "4.0.0: install, then --undo: inittab byte for byte as before" "[ $? = 0 ] && cmp -s $R/etc/inittab $R/tmp/orig"
fresh; cp $R/etc/inittab $R/tmp/orig; inst; sed -i "s#^HDMI:4:respawn:hdmiout\$#HDMI:4:respawn:/bin/sh -c 'export MALLOC_ARENA_MAX=1; exec hdmiout'#" $R/etc/inittab
bootdef --check; ok "4.0.0: an older Solo-NG's HDMI line is named" "grep -q '^HDMI: set by an older Solo-NG' $R/tmp/out"
bootdef --undo; ok "4.0.0: --undo takes an older Solo-NG's HDMI line back too" "[ $? = 0 ] && cmp -s $R/etc/inittab $R/tmp/orig"
# Open Solo 4.1.0 has all three lines itself: nothing may write /etc/inittab, and the file stays as it is
fresh; inst; image_tab built; i=$(ls -i $R/etc/inittab)
bootdef --check; ok "Open Solo 4.1.0: --check says built in" "[ \$(grep -c 'built into this Open Solo' $R/tmp/out) = 3 ] && ! grep -q MISSING $R/tmp/out"
bootdef --repair; ok "Open Solo 4.1.0: --repair writes nothing" "[ $? = 0 ] && [ ! -s $R/tmp/out ] && same_file '$i' $IMGT"
inst; ok "Open Solo 4.1.0: installing again writes nothing to inittab" "[ $? = 0 ] && same_file '$i' $IMGT && [ \$(grep -c '^HDMI:' $R/etc/inittab) = 1 ]"
bootdef --undo; ok "Open Solo 4.1.0: --undo writes nothing to inittab" "[ $? = 0 ] && same_file '$i' $IMGT"
fresh; inst; sed -i 's/^RCTX.*/#&/g' $R/etc/inittab; m=$(md5sum < $R/etc/inittab); bootdef --repair
ok "repair leaves the stick calibration's edit alone" "[ $? = 0 ] && [ \"\$(md5sum < $R/etc/inittab)\" = \"$m\" ]"

# Solo-NG is an add-on: a plain Open Solo 4.1.0 is the same again after install + uninstall
fresh41() {
    fresh; printf '4.1.0\ncontroller\n' > $R/VERSION; echo 4.1.0 > $R/STM_VERSION; image_tab built
    mkdir -p $R/mnt/rootfs.ro/firmware; echo stock41 > $R/mnt/rootfs.ro/firmware/artoo_4.1.0.bin
    (cd $R && md5sum etc/inittab etc/rc.local etc/hostapd.conf 3dr.fb.gz) > $R/tmp/stock.md5
}
asbefore() { (cd $R && md5sum -c tmp/stock.md5 >/dev/null 2>&1) && [ "$(readlink $R/usr/bin/psplash)" = /usr/bin/psplash-default ] && [ ! -e $B ]; }
fresh41; i=$(ls -i $R/etc/inittab); inst; rc=$?
ok "Open Solo 4.1.0: install, inittab not touched, screen build queued" "[ $rc = 0 ] && same_file '$i' $IMGT && [ -e $R/firmware/artoo_4.1.0-ng1.bin ]"
sh $B/uninstall.sh > $R/tmp/out 2>&1; rc=$?
ok "Open Solo 4.1.0: uninstall gives the stock files back" "[ $rc = 0 ] && asbefore && same_file '$i' $IMGT"
ok "Open Solo 4.1.0: uninstall takes the screen build out before it is flashed" "! ls $R/firmware/artoo_*.bin >/dev/null 2>&1"
fresh41; inst --no-screen-fw; echo 4.1.0-ng1 > $R/STM_VERSION; sh $B/uninstall.sh > $R/tmp/out 2>&1
ok "Open Solo 4.1.0: uninstall puts the image's own screen firmware back" "[ $? = 0 ] && [ \"\$(ls $R/firmware/artoo_*.bin)\" = $R/firmware/artoo_4.1.0.bin ] && [ \$(cat $R/firmware/artoo_4.1.0.bin) = stock41 ]"
fresh41; inst --no-screen-fw; echo 4.0.0-ng4 > $R/STM_VERSION; sh $B/uninstall.sh > $R/tmp/out 2>&1
ok "Open Solo 4.1.0 with a 4.0.0 Solo-NG screen: uninstall queues 4.1.0, not 4.0.0" "[ \"\$(ls $R/firmware/artoo_*.bin)\" = $R/firmware/artoo_4.1.0.bin ]"

# A later Open Solo is treated like 4.1.0
fresh41; printf '4.2.0\ncontroller\n' > $R/VERSION; echo 4.2.0 > $R/STM_VERSION; i=$(ls -i $R/etc/inittab)
mv $R/mnt/rootfs.ro/firmware/artoo_4.1.0.bin $R/mnt/rootfs.ro/firmware/artoo_4.2.0.bin; inst; rc=$?
ok "Open Solo 4.2.0: installs, inittab not touched, 4.1.0-ng1 queued and not ng4" "[ $rc = 0 ] && same_file '$i' $IMGT && [ \"\$(ls $R/firmware/artoo_*.bin)\" = $R/firmware/artoo_4.1.0-ng1.bin ]"
rm -f $R/firmware/artoo_*.bin; echo 4.1.0-ng1 > $R/STM_VERSION; sh $B/uninstall.sh > $R/tmp/out 2>&1
ok "Open Solo 4.2.0: uninstall puts its own screen firmware back" "[ \"\$(ls $R/firmware/artoo_*.bin)\" = $R/firmware/artoo_4.2.0.bin ]"

# First-time defaults (--vehicle)
fresh; inst --vehicle camera; ok "camera, first time: camera mode, OpenIPC's public key" "[ $? = 0 ] && [ \$(val VEHICLE) = camera ] && [ \$(md5sum < $B/keys/gs.key | cut -c1-32) = 24767056dc165963fe6db7794aee12cd ] && cmp -s $B/keys/gs.key $B/keys/drone.key"
fresh; inst --vehicle solo; ok "Solo, first time: Solo mode" "[ $? = 0 ] && [ \$(val VEHICLE) = solo ]"

# Screen firmware (2026-12-18: part of the installation)
fresh; inst; ok "screen firmware: ng4 queued for the next start" "[ $? = 0 ] && cmp -s $R/firmware/artoo_4.0.0-ng4.bin $B/firmware/artoo_4.0.0-ng4.bin && [ \$(ls $R/firmware/artoo_*.bin | wc -l) = 1 ]"
inst; ok "screen firmware: an update queues it once" "[ $? = 0 ] && [ \$(ls $R/firmware/artoo_*.bin | wc -l) = 1 ]"
echo 4.0.0-ng4 > $R/STM_VERSION; rm -f $R/firmware/artoo_*.bin; inst; ok "screen firmware: already ng4, nothing queued" "[ $? = 0 ] && ! ls $R/firmware/artoo_*.bin >/dev/null 2>&1"
sh $B/uninstall.sh >/dev/null 2>&1; ok "screen firmware: uninstall queues stock" "[ ! -e $B ] && [ \$(md5sum < $R/firmware/artoo_4.0.0.bin | cut -c1-32) = 076f39e948b9e67ce8ad4df2229082e7 ]"
fresh; echo other > $R/firmware/artoo_9.bin; inst; ok "screen firmware: another queued firmware is left alone" "[ $? = 0 ] && [ \$(cat $R/firmware/artoo_9.bin) = other ] && [ ! -e $R/firmware/artoo_4.0.0-ng4.bin ]"
fresh; inst --no-screen-fw; ok "screen firmware: --no-screen-fw queues nothing" "[ $? = 0 ] && ! ls $R/firmware/artoo_*.bin >/dev/null 2>&1"
ok "Solo, first time: OpenIPC's public key, for a camera later" "[ \$(md5sum < $B/keys/gs.key | cut -c1-32) = 24767056dc165963fe6db7794aee12cd ] && [ \"$(ls -l $B/keys/gs.key | cut -c1-10)\" = -rw------- ]"
m=$(md5sum < $B/keys/gs.key); sed -i 's/^CHANNEL=161/CHANNEL=149/' $B/etc/openipc.conf; inst --vehicle camera; ok "later runs leave settings and key alone" "[ \$(val CHANNEL) = 149 ] && [ \$(val VEHICLE) = solo ] && [ \"\$(md5sum < $B/keys/gs.key)\" = \"$m\" ]"
inst --vehicle ask --set-vehicle; ok "--set-vehicle: the setup's choice replaces it, rest kept" "[ \$(val VEHICLE) = ask ] && [ \$(val CHANNEL) = 149 ]"
inst --vehicle camera --set-vehicle; ok "--set-vehicle camera" "[ \$(val VEHICLE) = camera ]"
fresh; inst --vehicle ask; ok "both, first time: asks at power-on" "[ $? = 0 ] && [ \$(val VEHICLE) = ask ]"
# Solo Web Utility's own HDMI overlay (old-overlay.sh)
oldosd() { # as its install.sh leaves it, with settings $1
    mkdir -p $R/log/hdmi_osd $R/etc/rc4.d $R/etc/rc0.d $R/etc/rc6.d $R/etc/init.d
    printf '#!/bin/sh\n# old overlay\n' > $R/log/hdmi_osd/hdmi-osd.init; printf "$1" > $R/log/hdmi_osd/settings.conf
    cp $R/log/hdmi_osd/hdmi-osd.init $R/etc/init.d/hdmi-osd; chmod 755 $R/etc/init.d/hdmi-osd
    for l in rc4.d/S95 rc0.d/K05 rc6.d/K05; do ln -sf ../init.d/hdmi-osd $R/etc/${l}hdmi-osd; done
}
oldstarts() { [ -x $R/etc/init.d/hdmi-osd ] && [ -L $R/etc/rc4.d/S95hdmi-osd ] && [ -L $R/etc/rc0.d/K05hdmi-osd ] && [ -L $R/etc/rc6.d/K05hdmi-osd ]; }
oldgone() { [ ! -e $R/etc/init.d/hdmi-osd ] && [ -z "$(ls $R/etc/rc4.d $R/etc/rc0.d $R/etc/rc6.d | grep hdmi-osd)" ]; }
look() { echo "$(val OSD) $(val OSD_OPACITY) $(val OSD_TEXT_SIZE) $(val OSD_UNITS) $(val OSD_DIST_UNIT),$(val OSD_SPEED_UNIT) $(val OSD_BG) $(val OSD_MESSAGES)"; }
FULL='enabled=0\nopacity=40\nsize=large\nunits=imperial\nmessages=0\nmsg_secs=8\nspeed_unit=kn\ndist_unit=m\ntemp_unit=auto\npanels=blue\ncpu_temp=1\n'
fresh; oldosd "$FULL"; inst --check; ok "old overlay: the check changes nothing" "oldstarts"
inst --vehicle solo; ok "old overlay: install" "[ $? = 0 ]"
ok "old overlay: look taken over" "[ \"\$(look)\" = '0 40 l imperial m,kn blue 0' ]"; [ "$(look)" = '0 40 l imperial m,kn blue 0' ] || look
ok "old overlay: no longer starts, its files stay" "oldgone && [ -s $R/log/hdmi_osd/settings.conf ]"
ok "old overlay: settings are valid shell" "[ -z \"\$(sh $B/etc/openipc.conf 2>&1)\" ]"
sed -i 's/^OSD_OPACITY=[0-9]*/OSD_OPACITY=77/' $B/etc/openipc.conf; oldosd "$FULL"; inst
ok "old overlay back, update: own settings kept, it is off again" "[ \$(val OSD_OPACITY) = 77 ] && oldgone"
oldosd "$FULL"; sh $B/old-overlay.sh take-over >/dev/null; ok "old overlay back, next start: off again" "oldgone"
ok "web front in the package" "[ -x $B/bin/web_front ] && [ \$(val WEB_FRONT) = 1 ]"
ok "parameter service in the package" "[ -s $B/bin/param_server.py ] && [ -s $B/lib/swu/param_mgr.py ] && [ -s $B/lib/swu/presets.py ] && [ \$(val PARAM_SERVER) = 1 ]"
ok "cockpit service in the package" "[ -s $B/bin/cockpit_server.py ] && [ -s $B/bin/swu_service.py ] && [ -s $B/lib/swu/cockpit_mgr.py ] && [ \$(val COCKPIT_SERVER) = 1 ]"
ok "old overlay: cockpit video in the package" "[ -x $B/bin/cockpit_video ] && [ \$(val COCKPIT_VIDEO) = 1 ]"
ok "website in the package" "[ -s $B/bin/site_server.py ] && [ -s $B/share/site/index.html ] && [ -s $B/share/site/version.json ] && [ -s $B/lib/swu/auth.py ] && [ -s $B/lib/swu/calib_mgr.py ]"
# the controller packs itself before a Full Install and gets it back on an empty one (own-package.sh, put-back.sh)
sed -i -e 's/^CHANNEL=[0-9]*/CHANNEL=44/' $B/etc/openipc.conf; cp /tmp/pk1 $B/keys/gs.key; cp /tmp/pk2 $B/keys/drone.key; LID=$(val LINK_ID)
mkdir -p $R/log/solo-openipc/site $R/log/solo-openipc/params; echo mine > $R/log/solo-openipc/site/auth.json; echo P,1 > $R/log/solo-openipc/params/solo.param
sh $B/own-package.sh > /tmp/own.tgz 2>$R/tmp/out; ok "own package made" "[ $? = 0 ] && [ -s /tmp/own.tgz ] && [ ! -e $R/log/solo-openipc/own-package ]"; cat $R/tmp/out
mkdir -p $R/tmp/x; cp -r $B $R/tmp/x/before; oldosd "$FULL"; fresh; mkdir -p $R/tmp/own; tar xzf /tmp/own.tgz -C $R/tmp/own
sh $R/tmp/own/solo-ng-controller/put-back.sh > $R/tmp/out 2>&1; ok "own package put back" "[ $? = 0 ] && grep -q '^put back' $R/tmp/out"; [ -e $B ] || cat $R/tmp/out
ok "own package: settings and keys" "[ \$(val CHANNEL) = 44 ] && [ \$(val LINK_ID) = $LID ] && cmp -s /tmp/pk1 $B/keys/gs.key && cmp -s /tmp/pk2 $B/keys/drone.key"
ok "own package: password and parameter list, private" "[ \"\$(cat $R/log/solo-openipc/site/auth.json $R/log/solo-openipc/params/solo.param)\" = 'mine
P,1' ] && [ \"$(ls -l $R/log/solo-openipc/site/auth.json | cut -c1-10)\" = -rw------- ]"
ok "own package: the same programs" "(cd $P && grep -v 'files/etc/openipc.conf$' MANIFEST.md5 | grep ' files/' | sed 's| files/| |') > /tmp/pm && (cd $B && md5sum -c /tmp/pm >/dev/null 2>&1) && grep -q '# solo-openipc$' $R/etc/rc.local"
ok "own package: can pack itself again" "sh $B/own-package.sh 2>/dev/null | tar tzf - | grep -q solo-ng-controller/put-back.sh"
rm -f /tmp/own.tgz; fresh; oldosd "$FULL"; inst --vehicle solo
sh $B/uninstall.sh >/dev/null 2>&1; ok "old overlay: uninstall gives it back" "[ ! -e $B ] && oldstarts && [ ! -e $R/log/hdmi_osd/.solo-ng-took-over ]"
fresh; oldosd 'enabled=1\nopacity=65\nsize=medium\nunits=metric\nmessages=1\nmsg_secs=8\n'; inst --vehicle solo
ok "old overlay 0.7 settings: the same look" "[ \"\$(look)\" = '1 65 m metric , dark 1' ]"
fresh; oldosd 'enabled=1\nopacity=900\nsize=$(reboot)\nunits=;x\npanels=pink\n'; inst --vehicle solo
ok "old overlay, damaged settings: defaults" "[ \"\$(look)\" = '1 65 m metric , dark 1' ] && oldgone"
fresh; inst --vehicle solo; sh $B/uninstall.sh >/dev/null 2>&1; ok "no old overlay: none appears" "[ ! -e $R/etc/init.d/hdmi-osd ] && [ ! -e $R/log/hdmi_osd ]"
fresh; sed -i '1s/.*/3.0.0/' $R/VERSION; inst; ok "refused on another firmware" "[ $? != 0 ] && [ ! -e $R/opt/solo-openipc ]"
fresh; dd if=/tmp/pk1 of=/tmp/pk3 bs=10 count=1 2>/dev/null; inst --gs-key /tmp/pk3; ok "refused with a bad key" "[ $? != 0 ] && [ ! -e $R/opt/solo-openipc ]"
cp -r $P /log/solo-ng-pkgbad; echo x >> /log/solo-ng-pkgbad/files/lib.sh; sh /log/solo-ng-pkgbad/install.sh >/dev/null 2>&1; ok "refused when damaged" "[ $? != 0 ] && [ ! -e $R/opt/solo-openipc ]"
rm -rf $R /log/solo-ng-pkgbad /tmp/pk1 /tmp/pk2 /tmp/pk3 /tmp/pm
ok "real system untouched" "[ \"$(real | md5sum)\" = \"$REAL0\" ]"
[ $F = 0 ] && echo PASS || echo FAILED
exit $F
