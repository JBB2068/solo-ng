#!/bin/sh
# Cross-compile a small SSH client for the 3DR Solo controller (Artoo): dropbear's
# dbclient + dropbearkey as one static binary (build/out/bin/dropbearmulti).
# bin/camera.py uses it to change an OpenIPC camera's settings over the WFB-NG IP
# tunnel (camera 10.5.0.10). See docs/camera-settings.md.
#
# Run on Ubuntu (WSL2 is fine), any directory:   sh build/build-dropbear.sh
# Needs gcc-arm-linux-gnueabihf (the same toolchain as build/build-wfb.sh).
#
# Static glibc: getpwuid() & co. would load Artoo's older NSS libraries and abort, so
# build/dropbear-nonss.c answers them (root, HOME from the environment).
set -eu

DROPBEAR_REF=${DROPBEAR_REF:-DROPBEAR_2025.88}
HOST=arm-linux-gnueabihf
ARCHFLAGS="-march=armv7-a -mtune=cortex-a9 -mfpu=neon -mfloat-abi=hard"

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC=$ROOT/build/src
WORK=${WORK:-$HOME/artoo-wfb-build}
OUT=$ROOT/build/out/bin
JOBS=${JOBS:-2}

command -v $HOST-gcc >/dev/null || { echo "missing $HOST-gcc (apt install gcc-$HOST)"; exit 1; }
mkdir -p "$SRC" "$WORK" "$OUT"
if [ ! -d "$SRC/dropbear/.git" ]; then
    git clone --depth 1 --branch "$DROPBEAR_REF" https://github.com/mkj/dropbear.git "$SRC/dropbear"
fi
COMMIT=$(git -C "$SRC/dropbear" rev-parse HEAD)

rm -rf "$WORK/dropbear"; cp -a "$SRC/dropbear" "$WORK/dropbear"
cd "$WORK/dropbear"
# Client only: no server, no X11 / agent forwarding, no zlib.
cat > localoptions.h <<'EOF'
#define DROPBEAR_X11FWD 0
#define DROPBEAR_CLI_AGENTFWD 0
#define DROPBEAR_SVR_AGENTFWD 0
#define DROPBEAR_CLI_PROXYCMD 0
#define DROPBEAR_CLI_NETCAT 0
#define DROPBEAR_SVR_PASSWORD_AUTH 0
EOF
[ -x configure ] || autoconf
# No NSS: root's passwd entry without loading Artoo's (older) NSS libraries.
$HOST-gcc -Os $ARCHFLAGS -c "$ROOT/build/dropbear-nonss.c" -o "$WORK/dropbear/nonss.o"
CC=$HOST-gcc CFLAGS="-Os $ARCHFLAGS" LDFLAGS="-static $WORK/dropbear/nonss.o" \
    ./configure --host=$HOST --disable-zlib --disable-lastlog --disable-utmp --disable-utmpx \
    --disable-wtmp --disable-wtmpx --disable-pututline --disable-pututxline --disable-syslog \
    --disable-harden
make -j"$JOBS" PROGRAMS="dbclient dropbearkey" MULTI=1 STATIC=1
$HOST-strip dropbearmulti
install -m 0755 dropbearmulti "$OUT/dropbearmulti"
cd "$OUT"
file dropbearmulti
{
    echo "built $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "dropbear $DROPBEAR_REF $COMMIT (dbclient dropbearkey, static)"
    md5sum dropbearmulti
} > BUILDINFO-dropbear.txt
cat BUILDINFO-dropbear.txt
