#!/bin/sh
# Build the host renderer from a firmware build's (patched) sources and draw pages.
#   sim.sh <build out dir (has src-tree/)> <out.png> "<text>" ["<second text>"]
# Uses the build's src-tree/src/{gfx,ui_updater,ui_color,resources-gen}.cpp unchanged;
# only the LCD, flight manager, buttons and timing are stubbed.
set -e
B=$1; OUT=$2; shift 2
HERE=$(cd "$(dirname "$0")" && pwd)
W=$B/sim
rm -rf "$W"; mkdir -p "$W/stm32"
S=$B/src-tree/src
cp "$S/gfx.cpp" "$S/gfx.h" "$S/ui_updater.cpp" "$S/ui_updater.h" "$S/ui_color.cpp" "$S/ui_color.h" \
   "$S/ui_events.h" "$S/resources-gen.cpp" "$S/resources-gen.h" "$W/"
cp "$HERE/ili9341parallel.h" "$HERE/sim.cpp" "$W/"
cp "$HERE/stubs.h" "$W/stm32/common.h"
printf '#include "common.h"\n' > "$W/stm32/systime.h"
printf '#include "gfx.h"\n' > "$W/ui.h"
cat > "$W/flightmanager.h" <<'EOF'
#include "stm32/common.h"
class FlightManager { public: static FlightManager instance; bool arm; FlightManager() : arm(false) {} bool armed() const { return arm; } };
EOF
cat > "$W/button.h" <<'EOF'
#include "stm32/common.h"
namespace Io { enum ButtonID { ButtonA = 4 }; }
class Button { public: enum Event { ClickRelease }; Io::ButtonID id() const { return Io::ButtonA; } };
EOF
g++ -std=c++11 -O1 -w -I"$W" -o "$W/sim" "$W"/*.cpp
"$W/sim" "$W/out.ppm" "$@"
python3 -c "from PIL import Image; import sys; Image.open(sys.argv[1]).resize((640,480), Image.NEAREST).save(sys.argv[2])" "$W/out.ppm" "$OUT"
echo "wrote $OUT"
