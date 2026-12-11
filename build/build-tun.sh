#!/bin/sh
# Build tun.ko (the kernel's TUN/TAP driver) for the stock Artoo kernel, so wfb_tun
# can open the IP tunnel that OpenIPC air units (Sphere Link) offer over the link.
# The controller's kernel was built without it (no /dev/net/tun).
#
# Running kernel: 3.10.17-rt12-1.0.0_ga+g4176d57, SMP preempt, modversions.
# Source: OpenSolo/imx6-linux tag sololink_v1.3.0-5 (= commit 4176d57), plus the
# rt12 patch and OpenSolo's patches from meta-3dr (recipes-kernel/linux), config
# imx6solo_artoo_defconfig: the same recipe that built the controller's kernel.
#
# MODVERSIONS: the module carries a CRC for every kernel symbol it uses, and they
# must equal the running kernel's. They are not re-derived from this tree: they are
# read from the controller itself (kcrctab, via /dev/mem, read-only) and written to
# Module.symvers, so modpost stamps the real ones.
#
#   sh build/build-tun.sh             # needs ssh access to the controller (artoo)
# Output: build/out/lib/tun.ko
#
# A modern GCC is used (Ubuntu's arm-linux-gnueabihf-gcc): -std=gnu89, a
# compiler-gccNN.h copy, ARMv7 soft-float flags and a get_user/put_user shim
# (build/tun-uaccess-fix.h) make 3.10 build with it. Tested 2026-12-04 on the
# controller: loads, tunnels traffic between two wfb_tun ends, unloads cleanly.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
WORK=${WORK:-$HOME/artoo-kmod}
K=$WORK/imx6-linux
OUT=$ROOT/build/out/lib
SSH="ssh -F $ROOT/scripts/host/ssh_config artoo"
CC=arm-linux-gnueabihf-
KFLAGS="-std=gnu89 -Wno-error -fno-pie -march=armv7-a -mfloat-abi=soft -mtune=cortex-a9"
mkdir -p "$WORK" "$OUT"

# ---- source + OpenSolo patches ----
cd "$WORK"
[ -d meta-3dr ] || git clone --depth 1 https://github.com/OpenSolo/meta-3dr.git
[ -d imx6-linux ] || git clone --depth 1 -b sololink_v1.3.0-5 https://github.com/OpenSolo/imx6-linux.git
[ -f patch-3.10.17-rt12.patch.bz2 ] || wget -O patch-3.10.17-rt12.patch.bz2 \
    https://www.kernel.org/pub/linux/kernel/projects/rt/3.10/older/patch-3.10.17-rt12.patch.bz2
echo "ce219268f08eecccb39ff2b5be83657d53ca67cb1c6b81021494075197190351  patch-3.10.17-rt12.patch.bz2" | sha256sum -c
cd "$K"
if [ ! -f .artoo-patched ]; then
    python3 -c "import bz2,sys; sys.stdout.buffer.write(bz2.open('../patch-3.10.17-rt12.patch.bz2').read())" | patch -p1 -s
    P=$WORK/meta-3dr/recipes-kernel/linux/linux-imx-3.10.17
    for f in 0001-fix-build.patch 0002-fix-build-with-rt-enabled.patch 0003-no-split-ptlocks.patch 0004-uart-no-dma.patch; do
        patch -p1 -s < $P/$f
    done
    V=$($CC"gcc" -dumpversion | cut -d. -f1)
    [ -f include/linux/compiler-gcc$V.h ] || cp include/linux/compiler-gcc4.h include/linux/compiler-gcc$V.h
    cp arch/arm/configs/imx6solo_artoo_defconfig .config
    ./scripts/config --disable LOCALVERSION_AUTO --set-str LOCALVERSION "-1.0.0_ga+g4176d57"
    yes "" | make ARCH=arm LOCALVERSION= oldconfig > /dev/null
    make ARCH=arm CROSS_COMPILE=$CC LOCALVERSION= HOSTCFLAGS="-std=gnu89 -fcommon" KCFLAGS="-std=gnu89" modules_prepare
    touch .artoo-patched
fi
[ "$(cat include/config/kernel.release)" = "3.10.17-rt12-1.0.0_ga+g4176d57" ]

# ---- the running kernel's export CRCs -> Module.symvers ----
# Section bounds from /proc/kallsyms; kcrctab(+_gpl) is parallel to ksymtab(+_gpl).
$SSH 'grep -E " (__start___ksymtab|__start___ksymtab_gpl|__start___kcrctab|__stop___kcrctab_gpl)$" /proc/kallsyms' > "$WORK/bounds.txt"
b() { awk -v n="$1" '$3==n {print "0x"$1}' "$WORK/bounds.txt"; }
KS=$(b __start___ksymtab); KG=$(b __start___ksymtab_gpl); CS=$(b __start___kcrctab); CE=$(b __stop___kcrctab_gpl)
# kernel virt 0x80000000 = phys 0x10000000 on the i.MX6 (see /proc/iomem)
$SSH "dd if=/dev/mem bs=4 skip=\$(( ($CS - 0x80000000 + 0x10000000) / 4 )) count=\$(( ($CE - $CS) / 4 )) 2>/dev/null" > "$WORK/kcrctab.bin"
$SSH 'grep " __ksymtab_" /proc/kallsyms' > "$WORK/ksymtab.txt"
python3 - "$WORK/kcrctab.bin" "$WORK/ksymtab.txt" "$K/Module.symvers" "$KS" "$KG" "$CS" <<'EOF'
import struct, sys
crcs = open(sys.argv[1], "rb").read()
ks, kg, cs = int(sys.argv[4], 16), int(sys.argv[5], 16), int(sys.argv[6], 16)
out = []
for line in open(sys.argv[2]):
    a, _, name = line.split()
    a = int(a, 16)
    if not ks <= a < cs:
        continue
    i = (a - ks) // 8
    kind = "EXPORT_SYMBOL" if a < kg else "EXPORT_SYMBOL_GPL"
    out.append("0x%08x\t%s\tvmlinux\t%s" % (struct.unpack_from("<I", crcs, i * 4)[0], name[10:], kind))
open(sys.argv[3], "w").write("\n".join(sorted(out, key=lambda l: l.split("\t")[1])) + "\n")
print("%d exported symbols" % len(out))
EOF

# ---- tun.ko as an external module ----
D=$WORK/tun
rm -rf "$D"; mkdir -p "$D"
cp drivers/net/tun.c "$D/"
sed -i "/#include <asm\/uaccess.h>/r $ROOT/build/tun-uaccess-fix.h" "$D/tun.c"
printf 'obj-m := tun.o\nccflags-y := -DCONFIG_TUN_MODULE=1\n' > "$D/Makefile"
make ARCH=arm CROSS_COMPILE=$CC LOCALVERSION= KCFLAGS="$KFLAGS" M="$D" modules
cp "$D/tun.ko" "$OUT/tun.ko"
strings "$OUT/tun.ko" | grep '^vermagic='
md5sum "$OUT/tun.ko"
