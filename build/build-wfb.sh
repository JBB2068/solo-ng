#!/bin/sh
# Cross-compile the WFB-NG data plane for the 3DR Solo controller (Artoo).
#
# Target: i.MX6 Solo, ARMv7-A Cortex-A9, NEON, hard-float, EGLIBC 2.18, kernel 3.10.
# Output: fully static binaries (no shared libs needed on Artoo) in build/out/bin/:
#   wfb_rx  wfb_tx  wfb_keygen  wfb_tx_cmd  wfb_tun
# wfb_tun also needs the kernel's tun driver, which Artoo lacks: build/build-tun.sh.
#
# Run on Ubuntu 22.04/24.04 (WSL2 is fine) from anywhere:
#   sh build/build-wfb.sh            # installs apt deps if missing, then builds
#   SKIP_APT=1 sh build/build-wfb.sh # skip the apt step
#
# Static glibc from the Ubuntu cross toolchain is used instead of linking against
# Artoo's EGLIBC 2.18. wfb-ng does no hostname lookups (no NSS), so static glibc is
# safe, and glibc's minimum kernel (3.2) is below Artoo's 3.10.
set -eu

# ---- pinned versions (wfb-ng must stay protocol-compatible with the air unit) ----
WFB_REF=${WFB_REF:-wfb-ng-25.01.2}
SODIUM_REF=${SODIUM_REF:-1.0.20-RELEASE}
PCAP_REF=${PCAP_REF:-libpcap-1.10.5}
EVENT_REF=${EVENT_REF:-release-2.1.12-stable}   # wfb_tun (IP tunnel to OpenIPC air units)

HOST=arm-linux-gnueabihf
ARCHFLAGS="-march=armv7-a -mtune=cortex-a9 -mfpu=neon -mfloat-abi=hard"

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC=$ROOT/build/src          # git checkouts (gitignored)
WORK=${WORK:-$HOME/artoo-wfb-build}  # build tree on the Linux filesystem (fast, case-sensitive)
PREFIX=$WORK/sysroot
OUT=$ROOT/build/out/bin
JOBS=${JOBS:-2}   # kept low: the dev PC blue-screened once under WSL1 load

if [ "${SKIP_APT:-0}" != 1 ]; then
    need=""
    for p in gcc-$HOST g++-$HOST make git autoconf automake libtool pkg-config flex bison file; do
        dpkg -s "$p" >/dev/null 2>&1 || need="$need $p"
    done
    if [ -n "$need" ]; then
        echo ">> apt install:$need"
        sudo apt-get update
        sudo apt-get install -y $need
    fi
fi

mkdir -p "$SRC" "$WORK" "$PREFIX" "$OUT"

fetch() { # url ref dir
    if [ ! -d "$SRC/$3/.git" ]; then
        git clone --depth 1 --branch "$2" "$1" "$SRC/$3"
    fi
    git -C "$SRC/$3" rev-parse HEAD
}
echo ">> sources"
fetch https://github.com/jedisct1/libsodium.git      "$SODIUM_REF" libsodium
fetch https://github.com/the-tcpdump-group/libpcap.git "$PCAP_REF"   libpcap
fetch https://github.com/svpcom/wfb-ng.git            "$WFB_REF"    wfb-ng

export CC=$HOST-gcc CXX=$HOST-g++ AR=$HOST-ar RANLIB=$HOST-ranlib STRIP=$HOST-strip
export CFLAGS="-O2 $ARCHFLAGS"

# ---- libsodium (static) ----
if [ ! -f "$PREFIX/lib/libsodium.a" ]; then
    echo ">> libsodium"
    rm -rf "$WORK/libsodium"; cp -a "$SRC/libsodium" "$WORK/libsodium"
    cd "$WORK/libsodium"
    [ -x configure ] || ./autogen.sh -s
    ./configure --host=$HOST --prefix="$PREFIX" --disable-shared --enable-static \
        --disable-pie
    make -j"$JOBS" && make install
fi

# ---- libpcap (static, Linux capture only) ----
if [ ! -f "$PREFIX/lib/libpcap.a" ]; then
    echo ">> libpcap"
    rm -rf "$WORK/libpcap"; cp -a "$SRC/libpcap" "$WORK/libpcap"
    cd "$WORK/libpcap"
    [ -x configure ] || ./autogen.sh
    ./configure --host=$HOST --prefix="$PREFIX" --disable-shared --enable-static \
        --with-pcap=linux --without-libnl --disable-usb --disable-netmap \
        --disable-bluetooth --disable-dbus --disable-rdma --disable-remote
    make -j"$JOBS" && make install
fi

# ---- libevent core (static; only wfb_tun needs it) ----
if [ ! -f "$PREFIX/lib/libevent_core.a" ]; then
    echo ">> libevent"
    if [ ! -d "$SRC/libevent/.git" ]; then
        git clone --depth 1 --branch "$EVENT_REF" https://github.com/libevent/libevent.git "$SRC/libevent"
    fi
    rm -rf "$WORK/libevent"; cp -a "$SRC/libevent" "$WORK/libevent"
    cd "$WORK/libevent"
    [ -x configure ] || ./autogen.sh
    ./configure --host=$HOST --prefix="$PREFIX" --disable-shared --enable-static \
        --disable-openssl --disable-samples --disable-libevent-regress --disable-debug-mode
    make -j"$JOBS" && make install
fi

# ---- wfb-ng data plane ----
echo ">> wfb-ng"
rm -rf "$WORK/wfb-ng"; cp -a "$SRC/wfb-ng" "$WORK/wfb-ng"
cd "$WORK/wfb-ng"
COMMIT=$(git rev-parse HEAD)
VERSION=$(echo "$WFB_REF" | grep -Eo '[0-9]+\.[0-9]+(\.[0-9]+)?' || echo 0.0.0)
make -j"$JOBS" wfb_rx wfb_tx wfb_keygen wfb_tx_cmd wfb_tun \
    CC="$CC" CXX="$CXX" VERSION="$VERSION" COMMIT="$COMMIT" RELEASE=artoo \
    CFLAGS="-I$PREFIX/include $ARCHFLAGS" \
    LDFLAGS="-L$PREFIX/lib -static -s"

for b in wfb_rx wfb_tx wfb_keygen wfb_tx_cmd wfb_tun; do
    install -m 0755 "$b" "$OUT/$b"
done

cd "$OUT"
file wfb_rx wfb_tx wfb_keygen wfb_tx_cmd
{
    echo "built $(date -u +%Y-%m-%dT%H:%M:%SZ) on $(uname -sr)"
    echo "toolchain $($CC --version | head -n1)"
    echo "wfb-ng $WFB_REF $COMMIT"
    echo "libsodium $SODIUM_REF $(git -C "$SRC/libsodium" rev-parse HEAD)"
    echo "libpcap $PCAP_REF $(git -C "$SRC/libpcap" rev-parse HEAD)"
    sha256sum wfb_rx wfb_tx wfb_keygen wfb_tx_cmd
    md5sum wfb_rx wfb_tx wfb_keygen wfb_tx_cmd   # Artoo only has md5sum
} > BUILDINFO.txt
cat BUILDINFO.txt
echo ">> done: $OUT"
