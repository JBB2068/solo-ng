#!/bin/sh
# Build the Solo-NG HDMI boot splash: the Solo-NG logo centred on black, as a
# raw 1280x720 RGB565 framebuffer image, gzipped like the stock /3dr.fb.gz.
# Run in WSL2 (needs ffmpeg with librsvg, gzip):
#   wsl -d Ubuntu -u root --cd "/mnt/c/Users/User/Documents/OpenIPC Artoo" -- sh scripts/host/make-splash.sh
# Logo: assets/brand/solo-ng-logo.svg (scripts/host/make-logo.py).
set -e
W=1280; H=720
BG=${BG:-black}
LOGO=${LOGO:-assets/brand/solo-ng-logo.svg}
LOGO_W=${LOGO_W:-640}     # logo width in pixels
OUT=build/out/splash
mkdir -p "$OUT"

# Render the SVG at the target width, then centre it on the background.
ffmpeg -loglevel error -y -width $LOGO_W -i "$LOGO" "$OUT/logo.png"
ffmpeg -loglevel error -y -f lavfi -i "color=c=$BG:s=${W}x${H}" -i "$OUT/logo.png" \
    -filter_complex "[0][1]overlay=(W-w)/2:(H-h)/2:format=auto" -frames:v 1 "$OUT/solo-ng-splash.png"
# Framebuffer format on Artoo: 1280x720, 16 bpp RGB565 little-endian, stride 2560.
ffmpeg -loglevel error -y -i "$OUT/solo-ng-splash.png" -pix_fmt rgb565le -f rawvideo "$OUT/solo-ng.fb"
gzip -9 -f -n "$OUT/solo-ng.fb"
ls -l "$OUT"
