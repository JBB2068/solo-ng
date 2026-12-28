#!/bin/sh
# Hook Solo-NG into the controller's boot.
#   sh install-boot-default.sh          install
#   sh install-boot-default.sh --undo   back to stock Open Solo boot
#   sh install-boot-default.sh --check  show what is in effect
#   sh install-boot-default.sh --repair  boot.sh, at every start: put the two /etc/inittab lines back
#                                       after an Open Solo update (it deletes that file)
#   (--switch is accepted as the old name of a plain install)
#
# The controller always boots as a normal 3DR Solo controller (pairing, stock
# app, HDMI); boot.sh starts the A + B watcher and, for VEHICLE=camera or ask,
# the OpenIPC camera mode (docs/vehicle-choice.md).
# Changes (all in the rw overlay; a factory reset / clean install also undoes them):
#  1. /etc/rc.local: one line that runs /opt/solo-openipc/boot.sh.
#  2. /etc/inittab: re-enables stock entries an older install commented out
#     (prefix "#solo-openipc# ", the removed dedicated ground-station boot), and
#     starts stm32 and telem_ctrl with 512 KB thread stacks. They lock all their memory, and
#     seven stacks of the usual 8 MB (most ever used: 39 KB) took 56 of the 174 MB that programs
#     share here (the rest of the 512 MB is kept for video). A controller left on overnight ran
#     out of memory (2026-12-17). The stock stick calibration and update scripts, which comment
#     the RCTX line out and in, work with it.
#     Only a line that is exactly 4.0.0's stock one is replaced, and only by exactly our line;
#     --undo does the reverse, so the file comes back byte for byte. Open Solo 4.1.0 has both
#     lines itself: then nothing is written, not by the install, --repair or --undo.
#     The HDMI line is never added or changed (Jon, 2026-12-21: Open Solo 4.1.0 has
#     MALLOC_ARENA_MAX=1 for hdmiout itself). --undo only takes back the one an older Solo-NG
#     put on 4.0.0, where the image has the stock line.
# Backups: /etc/inittab.solo-openipc.bak, /etc/rc.local.solo-openipc.bak (made once).
# Takes effect at the next boot.
set -e
R=${SOLO_NG_ROOT:-}      # empty, except in package/controller/test-package.sh
TAG="#solo-openipc# "
LINE="[ -x /opt/solo-openipc/boot.sh ] && /opt/solo-openipc/boot.sh || true  # solo-openipc"

TAB=$R/etc/inittab
IMG=$R/mnt/rootfs.ro/etc/inittab        # Open Solo's own, in the read-only system image
IDS="RCTX TLM"       # the lines Solo-NG sets
OLD_IDS="RCTX TLM HDMI"   # and the ones older versions set (taken back by --undo)
old_line() {        # as Open Solo 4.0.0 has it
    case $1 in
    RCTX) echo "RCTX:345:respawn:stm32" ;;
    TLM)  echo "TLM:4:respawn:telem_ctrl" ;;
    HDMI) echo "HDMI:4:respawn:hdmiout" ;;
    esac
}
our_line() {
    case $1 in
    RCTX) echo "RCTX:345:respawn:/bin/sh -c 'ulimit -s 512; exec stm32'" ;;
    TLM)  echo "TLM:4:respawn:/bin/sh -c 'ulimit -s 512; exec telem_ctrl'" ;;
    HDMI) echo "HDMI:4:respawn:/bin/sh -c 'export MALLOC_ARENA_MAX=1; exec hdmiout'" ;;
    esac
}
line_in() { sed -n "/^$1:/{p;q;}" "$2" 2>/dev/null || true; }       # id, file
image_has() {       # id: the installed Open Solo has our line itself
    [ "$(line_in $1 $IMG)" = "$(our_line $1)" ]
}
put_line() {        # id, line. A new file, then renamed: a half-written inittab would not boot
    L="$2" awk -F: -v id="$1" '$1 == id { print ENVIRON["L"]; next } { print }' $TAB > $TAB.new
    [ "$(wc -l < $TAB.new)" = "$(wc -l < $TAB)" ] && [ "$(line_in $1 $TAB.new)" = "$2" ] || \
        { rm -f $TAB.new; echo "$TAB not changed: no space?" >&2; return 1; }
    chmod 644 $TAB.new; mv $TAB.new $TAB
}
small_stacks() {    # only the untouched 4.0.0 lines, nothing else
    for id in $IDS; do
        [ "$(line_in $id $TAB)" != "$(old_line $id)" ] || put_line $id "$(our_line $id)" || return 1
    done
}
stock_stacks() {    # the reverse: our line back to 4.0.0's, unless this Open Solo has ours itself
    for id in $OLD_IDS; do
        [ "$(line_in $id $TAB)" != "$(our_line $id)" ] || image_has $id || put_line $id "$(old_line $id)" || return 1
    done
}
untag() {           # only if there is something to change
    ! grep -q "^$TAG" $R/etc/inittab || sed -i "s/^$TAG//" $R/etc/inittab
}
to_repair() {       # the ids that are back to the old stock line
    for id in $IDS; do [ "$(line_in $id $TAB)" != "$(old_line $id)" ] || echo $id; done
}

case "$1" in
--undo)
    untag
    stock_stacks
    ! grep -q '# solo-openipc$' $R/etc/rc.local || sed -i '/# solo-openipc$/d' $R/etc/rc.local
    sync
    echo "stock boot restored (reboot to apply); backups kept in $R/etc/*.solo-openipc.bak"
    exit 0 ;;
--check)
    echo "== disabled inittab entries (old installs only)"; grep "^$TAG" $R/etc/inittab || echo "(none)"
    echo "== small stacks (stm32, telem_ctrl), hdmiout memory"
    for id in $OLD_IDS; do
        l=$(line_in $id $TAB)
        if [ "$l" = "$(our_line $id)" ]; then
            if image_has $id; then w="built into this Open Solo"
            elif [ $id = HDMI ]; then w="set by an older Solo-NG: --undo puts back Open Solo's"
            else w="set by Solo-NG"; fi
        elif [ "$l" = "$(old_line $id)" ]; then
            if [ $id = HDMI ]; then w="stock (Solo-NG leaves it)"; else w="MISSING: sh $0 puts it back"; fi
        else w="changed by hand, or commented out (left alone)"; fi
        echo "$id: $w: ${l:-(no line)}"
    done
    echo "== rc.local hook"; grep "# solo-openipc$" $R/etc/rc.local || echo "(none)"
    exit 0 ;;
--repair)
    IDS_OFF=$(to_repair | tr '\n' ' ')
    [ -n "$IDS_OFF" ] || exit 0          # the usual case: not even read-write
    small_stacks || { echo "inittab: ${IDS_OFF}lost their memory settings and could not be put back"; exit 1; }
    sync
    # init has read the file already. It runs boot.sh before it starts these programs, so reading
    # it again now makes them start right in this same boot.
    [ -n "$R" ] || telinit q || true
    echo "inittab: memory settings of ${IDS_OFF}were gone (an Open Solo update removes them): put back"
    exit 0 ;;
""|--switch) ;;
*) echo "usage: $0 [--undo|--check|--repair|--switch]"; exit 1 ;;
esac

[ -x $R/opt/solo-openipc/boot.sh ] || { echo "missing $R/opt/solo-openipc/boot.sh"; exit 1; }
[ -e $R/etc/inittab.solo-openipc.bak ] || cp -p $R/etc/inittab $R/etc/inittab.solo-openipc.bak
[ -e $R/etc/rc.local.solo-openipc.bak ] || cp -p $R/etc/rc.local $R/etc/rc.local.solo-openipc.bak

# stock services stay on; solo-ng-mode.sh pauses them while in camera mode
untag
small_stacks
# BOOT_MODE / BOOT_VIDEO (dedicated ground-station boot) were removed on 2026-12-13
sed -i '/^BOOT_MODE=/d; /^BOOT_VIDEO=/d; /^# BOOT_MODE/d' $R/opt/solo-openipc/etc/openipc.conf

if ! grep -q "# solo-openipc$" $R/etc/rc.local; then
    # insert before the final "exit 0"
    awk -v l="$LINE" '/^exit 0/ && !done { print l; done=1 } { print }' $R/etc/rc.local > $R/etc/rc.local.new
    grep -q "# solo-openipc$" $R/etc/rc.local.new || echo "$LINE" >> $R/etc/rc.local.new
    chmod 755 $R/etc/rc.local.new
    mv $R/etc/rc.local.new $R/etc/rc.local
fi
sync
sh "$0" --check
echo "installed; reboot to apply"
