#!/bin/sh
# /opt/solo-openipc/old-overlay.sh
# Solo Web Utility's own HDMI overlay (/log/hdmi_osd) and the one in this package must not
# run at once. This one takes over; the old program and its settings stay on the disk.
#
#   old-overlay.sh settings    its look settings as openipc.conf lines (install.sh, first install)
#   old-overlay.sh take-over   no longer start it at power-on (install.sh, and boot.sh at every
#                              start, in case the Utility installed it again)
#   old-overlay.sh give-back   start it at power-on again, if take-over stopped that (uninstall.sh)
# Nothing is started or stopped here: it takes effect at the next start.

R=${SOLO_NG_ROOT:-}      # empty, except in test-package.sh
OLD=$R/log/hdmi_osd
INIT=$R/etc/init.d/hdmi-osd
MARK=$OLD/.solo-ng-took-over

# Value of $1 in its settings file, or nothing.
val() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\([A-Za-z0-9]*\).*/\1/p" $OLD/settings.conf | tail -n 1; }

case "$1" in
settings)
    [ -e $INIT ] && [ -s $OLD/settings.conf ] || exit 0
    case "$(val enabled)" in 0) echo OSD=0 ;; 1) echo OSD=1 ;; esac
    n=$(val opacity)
    case "$n" in ''|*[!0-9]*) ;; *) [ "$n" -ge 10 ] && [ "$n" -le 100 ] && echo OSD_OPACITY=$n ;; esac
    case "$(val size)" in small) echo OSD_TEXT_SIZE=s ;; medium) echo OSD_TEXT_SIZE=m ;; large) echo OSD_TEXT_SIZE=l ;; esac
    u=$(val units); case "$u" in metric|imperial) echo OSD_UNITS=$u ;; esac
    u=$(val dist_unit); case "$u" in m|ft) echo OSD_DIST_UNIT=$u ;; esac
    u=$(val speed_unit); case "$u" in ms|kmh|mph|kn) echo OSD_SPEED_UNIT=$u ;; esac
    u=$(val panels); case "$u" in dark|grey|blue|none) echo OSD_BG=$u ;; esac
    case "$(val messages)" in 0) echo OSD_MESSAGES=0 ;; esac
    ;;
take-over)
    [ -e $INIT ] || exit 0
    mkdir -p $OLD
    [ -s $OLD/hdmi-osd.init ] || cp $INIT $OLD/hdmi-osd.init || exit 1
    touch $MARK || exit 1
    rm -f $INIT $R/etc/rc4.d/S95hdmi-osd $R/etc/rc0.d/K05hdmi-osd $R/etc/rc6.d/K05hdmi-osd
    sync
    echo "Solo Web Utility's HDMI overlay no longer starts: this package draws it now"
    ;;
give-back)
    [ -e $MARK ] && [ -s $OLD/hdmi-osd.init ] || exit 0
    cp $OLD/hdmi-osd.init $INIT && chmod 755 $INIT || exit 1
    ln -sf ../init.d/hdmi-osd $R/etc/rc4.d/S95hdmi-osd
    ln -sf ../init.d/hdmi-osd $R/etc/rc0.d/K05hdmi-osd
    ln -sf ../init.d/hdmi-osd $R/etc/rc6.d/K05hdmi-osd
    rm -f $MARK
    sync
    echo "Solo Web Utility's HDMI overlay starts again from the next start"
    ;;
*) echo "usage: $0 settings|take-over|give-back"; exit 1 ;;
esac
exit 0
