#!/bin/sh
# Draw the telemetry top bar (the build's own ui_topbar.cpp, fonts and icons) on the PC.
#   topbar.sh <build out dir (has src-tree/)> <out.png> <sats> <millivolts> <batt %> "<shot text>"
# millivolts 65535 = no voltage known. Shows the top 48 rows of the screen.
set -e
B=$1; OUT=$2; shift 2
HERE=$(cd "$(dirname "$0")" && pwd)
W=$B/sim-topbar
rm -rf "$W"; mkdir -p "$W/stm32"
S=$B/src-tree/src
cp "$S/gfx.cpp" "$S/gfx.h" "$S/ui_color.cpp" "$S/ui_color.h" "$S/resources-gen.cpp" "$S/resources-gen.h" \
   "$S/ui_topbar.cpp" "$S/ui_topbar.h" "$S/telemetry.h" "$W/"
cp "$HERE/ili9341parallel.h" "$HERE/topbar.cpp" "$W/"
cp "$HERE/stubs.h" "$W/stm32/common.h"
cat >> "$W/stm32/common.h" <<'EOF'
#ifndef SIM_CLAMP
#define SIM_CLAMP
template <typename T> inline T clamp(T v, T lo, T hi) { return v < lo ? lo : (v > hi ? hi : v); }
#endif
EOF
printf '#include "common.h"\n' > "$W/stm32/systime.h"
cat > "$W/battery.h" <<'EOF'
#include "stm32/common.h"
class Battery { public: static Battery instance; unsigned uiLevel() const { return 80; } bool chargerIsPresent() const { return false; } };
EOF
cat > "$W/ui.h" <<'EOF'
#include "gfx.h"
#include "ui_color.h"
#include "telemetry.h"
#include "resources-gen.h"
namespace Event { enum ID { ShotInfoUpdated }; }
class Ui { public: static Ui instance; void pendEvent(Event::ID) {} };
class UiTelemetry { public: static const unsigned RssiMaxBars = 5; static unsigned rssiBars(int) { return 4; } };
class FlightManager { public: static FlightManager instance; Telemetry tv;
    const Telemetry & telemVals() const { return tv; } bool linkIsConnected() const { return true; } };
EOF
g++ -std=c++11 -O1 -w -I"$W" -o "$W/sim" "$W"/*.cpp
"$W/sim" "$W/out.ppm" "$@"
python3 -c "from PIL import Image; import sys; Image.open(sys.argv[1]).crop((0,0,320,48)).resize((960,144), Image.NEAREST).save(sys.argv[2])" "$W/out.ppm" "$OUT"
echo "wrote $OUT"
