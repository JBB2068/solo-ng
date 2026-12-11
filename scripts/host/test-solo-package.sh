#!/bin/sh
# test-solo-package.sh SOLO_PACKAGE.tar.gz   (any Linux as root, e.g. wsl -u root)
# Installs, updates and removes the Solo's package in a throwaway folder that stands in for "/".
T=$(mktemp -d); tar xzf "$1" -C $T || exit 1; P=$T/solo-ng-solo; R=$T/r; export SOLO_NG_ROOT=$R; F=0
command -v python >/dev/null || { mkdir $T/bin; ln -s "$(command -v python3)" $T/bin/python; PATH=$T/bin:$PATH; }
ok() { if eval "$2"; then echo "ok    $1"; else echo "FAIL  $1"; cat $T/out; F=1; fi; }
inst() { sh $P/install.sh "$@" > $T/out 2>&1; }
mkdir -p $R/etc $R/var/run $R/log; printf '4.0.0\n3dr-solo-imx6solo-x\n' > $R/VERSION
printf '#!/bin/sh\n# stock\nexit 0\n' > $R/etc/rc.local; cp $R/etc/rc.local $T/rc; B=$R/opt/solo-openipc
head -c 64 /dev/urandom > $T/k1; head -c 64 /dev/urandom > $T/k2
val() { (. $B/etc/air.conf; eval "echo \"\$$1\""); }
inst; ok "refused without a key" "[ $? != 0 ] && [ ! -e $B ]"
inst --drone-key $T/k1 --check; ok "check changes nothing" "[ $? = 0 ] && [ ! -e $B ]"
inst --drone-key $T/k1 --set CHANNEL=1 --set VIDEO_FEC_N=14; ok "install" "[ $? = 0 ]"
ok "settings match the controller" "[ \"\$(val CHANNEL)\" = 1 ] && [ \"\$(val VIDEO_FEC_N)\" = 14 ] && [ \"\$(val VIDEO_FEC_K)\" = 8 ]"
ok "key private" "cmp -s $T/k1 $B/keys/drone.key && [ \$(stat -c %a $B/keys/drone.key) = 600 ]"
ok "starts at boot, before exit 0" "grep -q '^\[ -x /opt/solo-openipc/air-boot.sh \]' $R/etc/rc.local && tail -n 1 $R/etc/rc.local | grep -q '^exit 0'"
ok "programs there and executable" "[ -x $B/bin/wfb_tx ] && [ -x $B/bin/vid_stop.py ] && [ -x $B/bin/air_ctl.py ] && [ -x $B/air-boot.sh ]"
sed -i 's/^VIDEO_BITRATE=[0-9]*/VIDEO_BITRATE=1200000/' $B/etc/air.conf
inst --drone-key $T/k2 --set CHANNEL=6; ok "update" "[ $? = 0 ]"
ok "update keeps settings, takes the new channel" "[ \$(val VIDEO_BITRATE) = 1200000 ] && [ \$(val CHANNEL) = 6 ]"
ok "new key in, old one kept" "cmp -s $T/k2 $B/keys/drone.key && cmp -s $T/k1 $B/keys/old-*/drone.key"
ok "one start-up line, backup made" "[ \$(grep -c '# solo-openipc$' $R/etc/rc.local) = 1 ] && ls $R/log/solo-openipc-backup/*.tar.gz >/dev/null"
inst --set 'CHANNEL=1;reboot'; ok "odd setting refused" "[ $? != 0 ]"
touch $R/var/run/solo-openipc-air.run; inst; ok "refused in WFB-NG mode" "[ $? != 0 ]"; rm $R/var/run/solo-openipc-air.run
sh $B/install-air-boot.sh --undo > $T/out; ok "start-up file as before" "cmp -s $T/rc $R/etc/rc.local"
printf '4.0.0\n3dr-controller-x\n' > $R/VERSION; inst; ok "refused on a controller" "[ $? != 0 ]"
printf '2.4.2\n3dr-solo-x\n' > $R/VERSION; inst; ok "refused on old firmware" "[ $? != 0 ]"
cd /; rm -rf $T
[ $F = 0 ] && echo PASS || echo FAILED
exit $F
