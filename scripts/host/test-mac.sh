#!/bin/bash
# test-mac.sh ZIP OUTDIR [old]   (on a Mac, from the repo root; contacts no real device)
# Unpacks the Mac setup like an owner would and lets the app itself run the whole setup against
# fake-devices.py on this Mac. The app's window is photographed on the way.
set -eu
zip=$1 out=$2 old=${3:-}
mkdir -p "$out"
out=$(cd "$out" && pwd)
ditto -x -k "$zip" "$out/app"
app="$out/app/Solo-NG Setup.app"
codesign --verify --deep --strict "$app"
python3 scripts/host/fake-devices.py ${old:+--old} 2201 2202 > "$out/devices.log" 2>&1 &
devices=$!
trap 'kill $devices; rm -rf "$out/app"' EXIT
for _ in $(seq 20); do grep -q "solo on port" "$out/devices.log" && break; sleep 1; done
(sleep 12; screencapture -x "$out/window.png" || true) &
rc=0
"$app/Contents/MacOS/Solo-NG Setup" --selftest "$out/result.txt" 2201 2202 $old || rc=$?
cat "$out/result.txt" "$out/devices.log"
codesign --verify --deep --strict "$app"      # it didn't change itself
[ -z "$old" ] || grep -q "solo: Open Solo 4 images arrived complete, 4 Cube files" "$out/devices.log"
[ "$rc" = 0 ] && tail -n 1 "$out/result.txt" | grep -qx OK
