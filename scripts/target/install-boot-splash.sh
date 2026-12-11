#!/bin/sh
# Make the Solo-NG splash the HDMI boot screen.
#   sh install-boot-splash.sh          install
#   sh install-boot-splash.sh --undo   put the stock Open Solo screens back
#
# The stock HDMI boot sequence on Open Solo 4:
#   1. rcS S00psplash.sh runs /usr/bin/psplash -> psplash-default
#      ("Please wait booting", image compiled into the binary)
#   2. inittab SPSC (runlevel 3) runs `zcat /3dr.fb.gz > /dev/fb0` (3DR logo),
#      which stays up while the controller idles.
# This replaces both without editing anything in /etc:
#   - /usr/bin/psplash (a symlink) -> /opt/solo-openipc/bin/psplash-openipc,
#     the old link kept as /usr/bin/psplash.bak
#   - /3dr.fb.gz -> the Solo-NG image, stock copy kept as /3dr.fb.gz.bak
# psplash-default itself is untouched. A clean install / factory reset of
# Open Solo also restores the stock files (they live in the rw overlay).
set -e
R=${SOLO_NG_ROOT:-}      # empty, except in package/controller/test-package.sh
BASE=$R/opt/solo-openipc
SPLASH=$BASE/share/solo-ng.fb.gz

if [ "$1" = "--undo" ]; then
    if [ -L $R/usr/bin/psplash.bak ] || [ -e $R/usr/bin/psplash.bak ]; then
        rm -f $R/usr/bin/psplash && mv $R/usr/bin/psplash.bak $R/usr/bin/psplash
    fi
    [ -s $R/3dr.fb.gz.bak ] && mv $R/3dr.fb.gz.bak $R/3dr.fb.gz
    sync
    ls -l $R/usr/bin/psplash $R/3dr.fb.gz
    echo "stock boot screens restored"
    exit 0
fi

[ -s $SPLASH ] || { echo "missing $SPLASH"; exit 1; }
[ -x $BASE/bin/psplash-openipc ] || { echo "missing $BASE/bin/psplash-openipc"; exit 1; }

# Back up once; never overwrite an existing backup.
if [ ! -e $R/usr/bin/psplash.bak ] && [ ! -L $R/usr/bin/psplash.bak ]; then
    mv $R/usr/bin/psplash $R/usr/bin/psplash.bak
else
    rm -f $R/usr/bin/psplash
fi
ln -s /opt/solo-openipc/bin/psplash-openipc $R/usr/bin/psplash

[ -e $R/3dr.fb.gz.bak ] || cp -p $R/3dr.fb.gz $R/3dr.fb.gz.bak
cp $SPLASH $R/3dr.fb.gz.new && mv $R/3dr.fb.gz.new $R/3dr.fb.gz
sync
ls -l $R/usr/bin/psplash $R/usr/bin/psplash.bak $R/3dr.fb.gz $R/3dr.fb.gz.bak
md5sum $R/3dr.fb.gz $R/3dr.fb.gz.bak $SPLASH
echo "Solo-NG boot splash installed"
