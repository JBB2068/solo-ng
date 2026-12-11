#!/bin/sh
# Build the Artoo STM32 (controller screen) firmware from the OpenSolo source, in WSL/Linux.
# Mirrors artoo/Tupfile without needing tup. Needs: gcc-arm-none-eabi, libnewlib-arm-none-eabi,
# libstdc++-arm-none-eabi-newlib, python3 + Pillow.
#
#   build-artoo-fw.sh <artoo source dir> <out dir> [patch file ...]
#
# The source dir is copied to <out dir>/src-tree; patches are applied to the copy
# (patch -p1 from the artoo dir). Result: <out dir>/artoo.bin (+ .elf, .map).
#   VERSION=...    version string (default: git describe --tags of the source)
#   STOCK_BIN=...  stock firmware .bin: take every image/glyph/palette from it (stockassets.py)
#                  so the screen looks exactly like stock, not like today's Pillow/FreeType
#   EXTRA_FLAGS=.. more compiler flags
set -e
SRC=$1; OUT=$2; shift 2
HERE=$(cd "$(dirname "$0")" && pwd)
[ -d "$SRC/src" ] || { echo "no artoo source at $SRC" >&2; exit 1; }
VER=${VERSION:-$(cd "$SRC" && git describe --tags 2>/dev/null || echo unknown)}

rm -rf "$OUT/src-tree" "$OUT/obj" "$OUT/warnings.txt"
mkdir -p "$OUT/obj"
cp -a "$SRC" "$OUT/src-tree"
rm -rf "$OUT/src-tree/.git" "$OUT/src-tree/obj"
cd "$OUT/src-tree"
for p in "$@"; do echo "patch: $p"; patch -p1 < "$p"; done

python3 -W ignore "$HERE/assetgen3.py" tools/assetgen.py resources/assets.cfg src

CXX=arm-none-eabi-g++
CXXFLAGS="-std=c++11 -Wextra -Wshadow -Wredundant-decls -Weffc++ -fno-common -ffunction-sections -fdata-sections -ffast-math -fno-exceptions -fno-threadsafe-statics -fno-rtti"
# Tupfile also has -Werror; gcc 14 warns about much the original toolchain did not
# (mostly in the generated mavlink headers), so warnings go to $OUT/warnings.txt instead.
CPPFLAGS="-Os -ggdb -Wall -Wundef -DMAVLINK_COMM_NUM_BUFFERS=1 $EXTRA_FLAGS"
ARCH="-mthumb -mcpu=cortex-m3 -msoft-float"

compile() {  # compile <file.cpp>
    $CXX $CXXFLAGS $CPPFLAGS $ARCH -c "$1" -o "$OUT/obj/$(basename "${1%.cpp}").o" 2>>"$OUT/warnings.txt" ||
        { grep -A3 'error' "$OUT/warnings.txt" | tail -40; exit 1; }
}
link() {
    arm-none-eabi-gcc --static --specs=nano.specs -nostartfiles -u _printf_float -L. -Tsrc/ldscript.ld \
        -Wl,-Map="$OUT/artoo.map",--cref,--gc-sections,-u,IVT $ARCH "$OUT"/obj/*.o \
        -Wl,--start-group -lc -lm -lgcc -lnosys -Wl,--end-group -o "$OUT/artoo.elf" 2>>"$OUT/warnings.txt"
}

for f in src/*.cpp src/stm32/*.cpp; do compile "$f"; done
printf '#include "src/version.h"\nconst char* Version::str() {return "%s";}\n' "$VER" |
    $CXX $CXXFLAGS $CPPFLAGS $ARCH -x c++ -c - -o "$OUT/obj/version.o"
link

if [ -n "$STOCK_BIN" ]; then
    python3 "$HERE/stockassets.py" "$STOCK_BIN" src/resources-gen.cpp "$OUT/artoo.elf"
    compile src/resources-gen.cpp
    link
fi

arm-none-eabi-objcopy -O binary "$OUT/artoo.elf" "$OUT/artoo.bin"
arm-none-eabi-size "$OUT/artoo.elf"
ls -l "$OUT/artoo.bin"
echo "version: $VER  (max 260096 bytes)"
