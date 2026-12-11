#!/bin/sh
# test-update-opensolo.sh   (any Linux, e.g. WSL; from the repo root)
# Runs package/controller/update-opensolo.sh in a throwaway folder with stand-ins for
# sololink_config, updater_msg.py and shutdown. Needs build/out/firmware/ (get-opensolo.py).
W=$(pwd); S=$W/package/controller/update-opensolo.sh; T=$(mktemp -d); cd $T || exit 1
export SOLO_NG_ROOT=$T/r; U=r/log/updates; F=0
mkdir -p bin $U r/mnt/rootfs.rw/etc
for c in sololink_config updater_msg.py shutdown; do printf '#!/bin/sh\necho "%s $*" >> %s/calls\n' $c $T > bin/$c; done
printf '#!/bin/sh\necho h; echo "/dev/x 7219696 121416 6708496 2%% /log"\n' > bin/df
chmod 755 bin/*; export PATH=$T/bin:$PATH
[ "$(command -v shutdown)" = $T/bin/shutdown ] || { echo "stand-ins not in use"; exit 1; }
ok() { if eval "$2"; then echo "ok    $1"; else echo "FAIL  $1"; cat out; F=1; fi; }
run() { sh $S $1 > out 2>&1; }
printf '4.0.0\n3dr-controller-x\n' > r/VERSION; run prepare; ok "refused on 4.0.0" "[ $? != 0 ] && [ ! -e calls ]"
printf '2.4.2\n3dr-solo-x\n' > r/VERSION; run prepare; ok "refused on a Solo" "[ $? != 0 ] && [ ! -e calls ]"
printf '0.6.12\n3dr-controller-x\n' > r/VERSION; run prepare; ok "prepare" "[ $? = 0 ] && grep -q 'update-prepare sololink' calls"
run start; ok "start without image refused" "[ $? != 0 ] && [ ! -e $U/UPDATE ]"
echo bad > $U/3dr-controller.tar.gz; run start; ok "damaged image refused, deleted" "[ $? != 0 ] && [ ! -e $U/UPDATE ] && [ ! -e $U/3dr-controller.tar.gz ]"
cp $W/build/out/firmware/3dr-controller.tar.gz $U/; touch $U/UPDATEFAILED r/mnt/rootfs.rw/etc/inittab r/mnt/rootfs.rw/STM_VERSION r/mnt/rootfs.rw/keep
run start; rc=$?; sleep 4; ok "real image: started" "[ $rc = 0 ] && grep -q 'UPDATE STARTED' out && grep -q 'shutdown -r now' calls"
ok "flags for a clean install" "[ -f $U/UPDATE ] && [ -f $U/RESETSETTINGS ] && [ ! -e $U/UPDATEFAILED ] && [ ! -e r/mnt/rootfs.rw/etc/inittab ] && [ ! -e r/mnt/rootfs.rw/STM_VERSION ] && [ -e r/mnt/rootfs.rw/keep ]"
ok "checksum file fits md5sum -c" "(cd $U && md5sum -c 3dr-controller.tar.gz.md5 >/dev/null 2>&1)"
cd /; rm -rf $T
[ $F = 0 ] && echo PASS || echo FAILED
exit $F
