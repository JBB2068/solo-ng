#!/bin/sh
# Build artoo_4.0.0-solo-ng.bin: the stock Open Solo 4.0.0 STM32 firmware with
# Solo-NG branding on the controller's own screen (data-only patch, see
# scripts/host/artoo-splash-patch.py):
#   - boot/shutdown logo "OPEN SOLO 4" -> Solo-NG logo (green triangle + wordmark)
#   - "waiting for Solo" screen: Solo drone icon -> green Solo triangle,
#     text -> "Solo-NG GS" (also changes the drone icon on the pairing screens)
# Run in WSL2 (needs git, ffmpeg with librsvg, python3-pil):
#   wsl -d Ubuntu -u root --cd "/mnt/c/Users/User/Documents/OpenIPC Artoo" -- sh scripts/host/make-artoo-splash.sh
# Inputs: build/out/artoo/artoo_4.0.0.bin (copied from the controller's
# /firmware/loaded/, md5 076f39e948b9e67ce8ad4df2229082e7) and the logo SVGs
# in assets/brand/ (scripts/host/make-logo.py).
set -e
OUT=build/out/artoo
SRC=${SRC:-$HOME/artoo-fw/OpenSolo}
LOGO=${LOGO:-assets/brand/solo-ng-logo.svg}
MARK=${MARK:-assets/brand/solo-ng-mark.svg}
LOGO_W=${LOGO_W:-220}
STOCK=$OUT/artoo_4.0.0.bin
[ -s "$STOCK" ] || { echo "missing $STOCK"; exit 1; }
echo "076f39e948b9e67ce8ad4df2229082e7  $STOCK" | md5sum -c -

if [ ! -d "$SRC" ]; then
    git clone --depth 1 --branch OpenSolo-4.0.0 https://github.com/OpenSolo/OpenSolo.git "$SRC"
fi
git -C "$SRC" checkout -q OpenSolo-4.0.0

# Logo flattened onto black (the STM32 clears the screen to black first).
flatten() {
    ffmpeg -loglevel error -y -i "$1" -filter_complex \
        "color=c=black:s=16x16[bg];[bg][0]scale2ref[bg2][fg];[bg2][fg]overlay=format=auto" -frames:v 1 "$2"
}
ffmpeg -loglevel error -y -width $LOGO_W -i "$LOGO" "$OUT/logo-rgba.png"
flatten "$OUT/logo-rgba.png" "$OUT/artoo-logo.png"
# The triangle alone, 53 px high like the Solo icon it replaces.
ffmpeg -loglevel error -y -height 53 -i "$MARK" "$OUT/symbol-rgba.png"
flatten "$OUT/symbol-rgba.png" "$OUT/artoo-symbol.png"

python3 -W ignore scripts/host/artoo-splash-patch.py --src "$SRC/artoo" --bin "$STOCK" \
    --out "$OUT/artoo_4.0.0-solo-ng.bin" \
    --image "Icon_Solo_Startup_Logo=$OUT/artoo-logo.png@${LEVELS:-4}" \
    --image "Icon_SoloWhite=$OUT/artoo-symbol.png@${LEVELS:-4}" \
    --string "waiting =Solo-NG " --string "for Solo=GS" \
    --preview-dir "$OUT"
md5sum "$OUT/artoo_4.0.0-solo-ng.bin" "$STOCK"
