#!/bin/sh
# Solo-NG install package for the 3DR Solo itself, on Open Solo 4.0.0 (the other half of the
# controller's package). Run as root on the Solo, from the unpacked package folder:
#
#   sh install.sh --check         only the checks, change nothing
#   sh install.sh                 install or update
#     --drone-key FILE    the controller's drone.key (needed the first time)
#     --set NAME=VALUE    a setting that has to match the controller (CHANNEL, LINK_ID ...)
#
# Changes /opt/solo-openipc/ (an earlier version is backed up to /log/solo-openipc-backup/,
# its settings and key are kept) and one line in /etc/rc.local (backup *.solo-openipc.bak).
# The flight controller and its parameters are not touched. The Solo still starts as a
# normal Solo and switches only when the controller asks. Undo: uninstall-air.sh.

R=${SOLO_NG_ROOT:-}      # empty, except in tests
BASE=$R/opt/solo-openipc
HERE=$(cd "$(dirname "$0")" && pwd)
CHECK=0; KEY=; SET=
die() { echo "STOP: $*" >&2; exit 1; }
while [ $# -gt 0 ]; do
    case "$1" in
    --check) CHECK=1 ;;
    --drone-key) KEY=$2; shift ;;
    --set) echo "$2" | grep -qE '^(CHANNEL|BANDWIDTH|LINK_ID|VIDEO_FEC_K|VIDEO_FEC_N)=[A-Za-z0-9]+$' || die "bad setting $2"
           SET="$SET $2"; shift ;;
    *) die "unknown option $1" ;;
    esac
    shift
done

echo "Solo-NG package for the Solo $(cat "$HERE/VERSION")"
[ "$(id -u)" = 0 ] || die "run it as root"
[ "$(sed -n 1p $R/VERSION 2>/dev/null)" = 4.0.0 ] || die "this needs Open Solo 4.0.0, found '$(sed -n 1p $R/VERSION 2>/dev/null)'"
case "$(sed -n 2p $R/VERSION)" in 3dr-solo*) ;; *) die "this is not a Solo" ;; esac
(cd "$HERE" && md5sum -c MANIFEST.md5 >/dev/null 2>&1) || die "the package is damaged (MANIFEST.md5)"
[ -e $R/var/run/solo-openipc-air.run ] && die "the Solo is in WFB-NG mode: switch back with A + B first"
[ -s $R/etc/rc.local ] || die "no /etc/rc.local"
[ -z "$KEY" ] || [ "$(wc -c < "$KEY")" = 64 ] || die "$KEY is not a WFB-NG key"
[ -n "$KEY" ] || [ -s $BASE/keys/drone.key ] || die "no radio key: give --drone-key"
D=$R/opt; [ -d $D ] || D=$R/
FREE=$(df -k $D 2>/dev/null | awk 'NR > 1 { n = $(NF-2) } END { print n + 0 }')
[ "${FREE:-0}" -gt 10000 ] || die "only $FREE KB free"
[ $CHECK = 1 ] && { echo "checks OK, nothing changed"; exit 0; }

umask 022
if [ -d $BASE ]; then
    B=$R/log/solo-openipc-backup; mkdir -p $B && chmod 700 $B || die "can't create $B"
    T=$B/opt-solo-openipc-$(date +%Y%m%d-%H%M%S).tar.gz
    tar czf $T -C $R/opt solo-openipc && [ -s $T ] || die "backup failed, nothing changed"
    chmod 600 $T; echo "backup: $T"
fi
(cd "$HERE/files" && find . -type d) | while read d; do mkdir -p "$BASE/$d" || exit 1; done || die "can't create $BASE"
(cd "$HERE/files" && find . -type f) | while read f; do
    [ "$f" = ./etc/air.conf ] && continue
    cp "$HERE/files/$f" "$BASE/$f.new" && chmod 755 "$BASE/$f.new" && mv "$BASE/$f.new" "$BASE/$f" || exit 1
done || die "copying failed; the backup (if any) is in /log/solo-openipc-backup"
rm -f $BASE/bin/*.pyc
cp "$HERE/VERSION" $BASE/VERSION

OLD=; [ -s $BASE/etc/air.conf ] && OLD=$BASE/etc/air.conf
python "$HERE/merge_conf.py" "$HERE/files/etc/air.conf" $OLD > $BASE/etc/air.conf.new || die "settings not merged"
for s in $SET; do
    sed -i "s|^${s%%=*}=[^ #]*|$s|" $BASE/etc/air.conf.new && grep -q "^$s" $BASE/etc/air.conf.new || die "$s not set"
done
sh -n $BASE/etc/air.conf.new || die "merged settings are not valid shell"
mv $BASE/etc/air.conf.new $BASE/etc/air.conf

mkdir -p $BASE/keys && chmod 700 $BASE/keys
if [ -n "$KEY" ] && ! cmp -s "$KEY" $BASE/keys/drone.key; then
    if [ -s $BASE/keys/drone.key ]; then
        o=$BASE/keys/old-$(date +%Y%m%d-%H%M%S); mkdir -p $o && cp -p $BASE/keys/drone.key $o/ || die "can't keep the old key"
    fi
    (umask 077; cp "$KEY" $BASE/keys/drone.key.new) && mv $BASE/keys/drone.key.new $BASE/keys/drone.key || die "key not installed"
    echo "installed drone.key"
fi
SOLO_NG_ROOT=$R sh $BASE/install-air-boot.sh >/dev/null || die "start at boot not set up"
grep -q '# solo-openipc$' $R/etc/rc.local || die "the rc.local line is missing"
(cd "$HERE" && grep ' files/' MANIFEST.md5 | grep -v 'files/etc/air.conf$' | sed 's| files/| |') > /tmp/solo-ng-verify.md5
(cd $BASE && md5sum -c /tmp/solo-ng-verify.md5) | grep -v ': OK$' && die "installed files differ from the package"
rm -f /tmp/solo-ng-verify.md5; sync
echo "installed $(cat $BASE/VERSION). Restart the Solo to use it."
