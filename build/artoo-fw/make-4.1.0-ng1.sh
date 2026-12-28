#!/bin/sh
# Build build/out/artoo_4.1.0-ng1.bin: the ng4 additions on the Open Solo 4.1.0 STM32 firmware (MAVLink2:
# starts in MAVLink1, switches when the Solo sends MAVLink2; signing off), with
#   - every image/glyph/palette taken from the stock 4.0.0 binary (the 4.1.0 source has the same assets),
#   - patches/0001-host-text-page.patch, 0002-vehicle-voltage.patch, 0003-waiting-version-tag.patch (as in ng4),
#   - the Solo-NG boot logo (scripts/host/artoo-splash-patch.py).
# First build 2026-12-20: 255756 bytes of 260096 (4.1.0 alone 253508), the patches apply without conflicts.
# Run in WSL2 from the repo root:  sh build/artoo-fw/make-4.1.0-ng1.sh
# Needs what make-ng4.sh needs, with $SRC at JBB2068/OpenSolo branch mavlink2-squashed (commit 522d610).
set -e
SRC=${SRC:-$HOME/artoo-fw/OpenSolo-4.1}
ART=${ART:-build/out/artoo}
WORK=${WORK:-$HOME/artoo-fw/build-4.1.0-ng1}
HERE=$(cd "$(dirname "$0")" && pwd)
STOCK=$(cd "$(dirname "$ART/artoo_4.0.0.bin")" && pwd)/artoo_4.0.0.bin
echo "076f39e948b9e67ce8ad4df2229082e7  $STOCK" | md5sum -c -
git -C "$SRC" merge-base --is-ancestor 522d610 HEAD || { echo "$SRC is not the Open Solo 4.1.0 source (mavlink2-squashed)"; exit 1; }

STOCK_BIN=$STOCK VERSION=4.1.0-ng1 sh "$HERE/build-artoo-fw.sh" "$SRC/artoo" "$WORK" \
    "$HERE/patches/0001-host-text-page.patch" "$HERE/patches/0002-vehicle-voltage.patch" "$HERE/patches/0003-waiting-version-tag.patch" 2>&1 | grep -v 'ld: \|note: the message above'

mkdir -p build/out
python3 -W ignore scripts/host/artoo-splash-patch.py --src "$SRC/artoo" \
    --bin "$WORK/artoo.bin" --out build/out/artoo_4.1.0-ng1.bin \
    --image "Icon_Solo_Startup_Logo=$ART/artoo-logo.png@4"
ls -l build/out/artoo_4.1.0-ng1.bin
md5sum build/out/artoo_4.1.0-ng1.bin
