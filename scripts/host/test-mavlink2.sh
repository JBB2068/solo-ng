#!/bin/sh
# test-mavlink2.sh ROOT...     (WSL or Linux, as root, from the repo root)
# Runs scripts/target/test-mavlink2.py with the Python 2.7 and pymavlink of a controller image. ROOT is an
# unpacked root file system (unsquashfs 3dr-controller-*.squashfs) of Open Solo 4.0.0, 4.1.0...; only its
# /tmp is written to. Needs qemu-user-binfmt. All ROOTs at the same time, each cut off from the network.
[ "$(id -u)" = 0 ] && [ -n "$1" ] || { sed -n 2,5p "$0"; exit 1; }
O=$(mktemp -d); BAD=0; N=0
for r in "$@"; do
    N=$((N + 1)); t=$(mktemp -d "$r/tmp/ngtest.XXXXXX"); d=/tmp/$(basename "$t")
    cp -r target-root/opt/solo-openipc/bin "$t/bin"; tr -d '\r' < scripts/target/test-mavlink2.py > "$t/test.py"
    ( unshare -n sh -c "ip link set lo up; exec chroot '$r' /usr/bin/python $d/test.py $d/bin" > $O/$N 2>&1; echo $? > $O/$N.rc; rm -rf "$t" ) &
done
wait
N=0
for r in "$@"; do
    N=$((N + 1)); echo "== $r: Open Solo $(head -n 1 "$r/VERSION")"; cat $O/$N; [ "$(cat $O/$N.rc)" = 0 ] || BAD=1
done
rm -rf $O; exit $BAD
