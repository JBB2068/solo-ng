#!/bin/sh
# own-package.sh   (controller): this controller's install package, made from what is installed, with its
# settings, radio keys, website password and parameter list. Goes to standard output as a .tar.gz.
#
# A Full Install of Open Solo erases this controller. The Solo asks for this before it starts one, keeps
# it in its own /log and puts it back afterwards with put-back.sh (package/drone/controller_keep.py).
# It holds keys: it goes to the paired Solo only, over its ssh login.
#
# R (SOLO_NG_ROOT) is an empty prefix, except in test-package.sh.

R=${SOLO_NG_ROOT:-}
BASE=$R/opt/solo-openipc
DATA=$R/log/solo-openipc
W=$DATA/own-package
P=$W/solo-ng-controller
die() { echo "own-package: $*" >&2; rm -rf $W; exit 1; }

umask 077
rm -rf $W; mkdir -p $P/files $P/data || die "no room"
trap 'rm -rf $W' EXIT
[ -s $BASE/VERSION ] && [ -s $BASE/share/own/install.sh ] || die "not a complete install"
cp $BASE/share/own/* $BASE/uninstall.sh $BASE/VERSION $P/ || die "copying failed"
# without keys/: they go separately, as install.sh takes them
for f in $BASE/*; do
    case "${f##*/}" in keys|VERSION|uninstall.sh) continue ;; esac
    cp -R $f $P/files/ || die "copying failed"
done
find $P/files \( -name '*.pyc' -o -name '*.new' -o -name '*.newc' \) -exec rm -f {} \;
cp $BASE/etc/openipc.conf $P/data/
for k in gs.key drone.key; do [ ! -s $BASE/keys/$k ] || cp $BASE/keys/$k $P/data/ || die "copying failed"; done
[ ! -s $DATA/site/auth.json ] || { mkdir $P/data/site && cp $DATA/site/* $P/data/site/; } || die "copying failed"
[ ! -s $DATA/params/solo.param ] || { mkdir $P/data/params && cp $DATA/params/solo.param $P/data/params/; } || die "copying failed"
(cd $P && find . -type f ! -path './data/*' | sed 's|^\./||' | sort | while read f; do md5sum "$f"; done) > $W/m && \
    mv $W/m $P/MANIFEST.md5 || die "no checksums"
tar czf - -C $W solo-ng-controller || die "packing failed"
