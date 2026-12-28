#!/bin/sh
# put-back.sh   (controller): install a package made by own-package.sh again, with the settings, keys,
# website password and parameter list in its data/. Started by the Solo after a Full Install
# (package/drone/controller_keep.py). Takes effect at the next start.

R=${SOLO_NG_ROOT:-}
HERE=$(cd "$(dirname "$0")" && pwd)
D=$HERE/data
[ -s $D/openipc.conf ] || { echo "STOP: no settings in this package" >&2; exit 1; }
set -- --conf $D/openipc.conf
[ ! -s $D/gs.key ] || set -- "$@" --gs-key $D/gs.key
[ ! -s $D/drone.key ] || set -- "$@" --drone-key $D/drone.key
sh $HERE/install.sh "$@" || exit 1
umask 077
for d in site params; do
    [ -d $D/$d ] || continue
    mkdir -p $R/log/solo-openipc/$d && cp $D/$d/* $R/log/solo-openipc/$d/ || { echo "STOP: $d not put back" >&2; exit 1; }
done
[ ! -d $R/log/solo-openipc/params ] || touch $R/log/solo-openipc/params/taken-over
sync
echo "put back"
