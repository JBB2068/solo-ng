#!/bin/sh
# Build build/out/artoo_4.0.0-ng4.bin (ng3 + stock waiting screen): OpenSolo 4.0.0 STM32 firmware from source, with
#   - every image/glyph/palette taken from the stock binary (looks exactly like stock),
#   - patches/0001-host-text-page.patch (full-screen text page, screen_page.py),
#   - patches/0002-vehicle-voltage.patch (vehicle battery voltage next to the satellite count, 0.0V shown too),
#   - patches/0003-waiting-version-tag.patch (stock "waiting for Solo" screen with a small tag at the bottom right: "NG", or what the host sends as updater msg 5, the Solo-NG version),
#   - the Solo-NG boot logo only (scripts/host/artoo-splash-patch.py); the waiting screen is stock (Jon, 2026-12-18).
# Run in WSL2 from the repo root:  sh build/artoo-fw/make-ng4.sh
# Needs: gcc-arm-none-eabi libnewlib-arm-none-eabi libstdc++-arm-none-eabi-newlib python3-pil,
# the OpenSolo source at $SRC (tag OpenSolo-4.0.0), the stock artoo_4.0.0.bin and the
# logo PNGs from scripts/host/make-artoo-splash.sh in $ART.
set -e
SRC=${SRC:-$HOME/artoo-fw/OpenSolo}
ART=${ART:-build/out/artoo}
WORK=${WORK:-$HOME/artoo-fw/build-ng4}
HERE=$(cd "$(dirname "$0")" && pwd)
STOCK=$(cd "$(dirname "$ART/artoo_4.0.0.bin")" && pwd)/artoo_4.0.0.bin
echo "076f39e948b9e67ce8ad4df2229082e7  $STOCK" | md5sum -c -
git -C "$SRC" describe --tags | grep -qx OpenSolo-4.0.0 || { echo "$SRC is not at OpenSolo-4.0.0"; exit 1; }

STOCK_BIN=$STOCK VERSION=4.0.0-ng4 sh "$HERE/build-artoo-fw.sh" "$SRC/artoo" "$WORK" \
    "$HERE/patches/0001-host-text-page.patch" "$HERE/patches/0002-vehicle-voltage.patch" "$HERE/patches/0003-waiting-version-tag.patch" 2>&1 | grep -v 'ld: \|note: the message above'

mkdir -p build/out
python3 -W ignore scripts/host/artoo-splash-patch.py --src "$SRC/artoo" \
    --bin "$WORK/artoo.bin" --out build/out/artoo_4.0.0-ng4.bin \
    --image "Icon_Solo_Startup_Logo=$ART/artoo-logo.png@4"
md5sum build/out/artoo_4.0.0-ng4.bin

