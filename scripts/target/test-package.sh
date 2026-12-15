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
ok "inittab as stock" "cmp -s $R/etc/inittab $R/etc/inittab.solo-openipc.bak"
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

# First-time defaults (--vehicle)
fresh; inst --vehicle camera; ok "camera, first time: camera mode, OpenIPC's public key" "[ $? = 0 ] && [ \$(val VEHICLE) = camera ] && [ \$(md5sum < $B/keys/gs.key | cut -c1-32) = 24767056dc165963fe6db7794aee12cd ] && cmp -s $B/keys/gs.key $B/keys/drone.key"
fresh; inst --vehicle solo; ok "Solo, first time: Solo mode" "[ $? = 0 ] && [ \$(val VEHICLE) = solo ]"
ok "Solo, first time: OpenIPC's public key, for a camera later" "[ \$(md5sum < $B/keys/gs.key | cut -c1-32) = 24767056dc165963fe6db7794aee12cd ] && [ \"$(ls -l $B/keys/gs.key | cut -c1-10)\" = -rw------- ]"
m=$(md5sum < $B/keys/gs.key); sed -i 's/^CHANNEL=161/CHANNEL=149/' $B/etc/openipc.conf; inst --vehicle camera; ok "later runs leave settings and key alone" "[ \$(val CHANNEL) = 149 ] && [ \$(val VEHICLE) = solo ] && [ \"\$(md5sum < $B/keys/gs.key)\" = \"$m\" ]"
inst --vehicle ask --set-vehicle; ok "--set-vehicle: the setup's choice replaces it, rest kept" "[ \$(val VEHICLE) = ask ] && [ \$(val CHANNEL) = 149 ]"
inst --vehicle camera --set-vehicle; ok "--set-vehicle camera" "[ \$(val VEHICLE) = camera ]"
fresh; inst --vehicle ask; ok "both, first time: asks at power-on" "[ $? = 0 ] && [ \$(val VEHICLE) = ask ]"
fresh; sed -i '1s/.*/3.0.0/' $R/VERSION; inst; ok "refused on another firmware" "[ $? != 0 ] && [ ! -e $R/opt/solo-openipc ]"
fresh; dd if=/tmp/pk1 of=/tmp/pk3 bs=10 count=1 2>/dev/null; inst --gs-key /tmp/pk3; ok "refused with a bad key" "[ $? != 0 ] && [ ! -e $R/opt/solo-openipc ]"
cp -r $P /log/solo-ng-pkgbad; echo x >> /log/solo-ng-pkgbad/files/lib.sh; sh /log/solo-ng-pkgbad/install.sh >/dev/null 2>&1; ok "refused when damaged" "[ $? != 0 ] && [ ! -e $R/opt/solo-openipc ]"
rm -rf $R /log/solo-ng-pkgbad /tmp/pk1 /tmp/pk2 /tmp/pk3 /tmp/pm
ok "real system untouched" "[ \"$(real | md5sum)\" = \"$REAL0\" ]"
[ $F = 0 ] && echo PASS || echo FAILED
exit $F
