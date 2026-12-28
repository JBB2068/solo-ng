#!/usr/bin/env python3
"""The files that put Open Solo 4.0.0 with Solo Web Utility on a new Solo -> build/out/solo-os/.

    python scripts/host/make-solo-os.py IMAGE.tar.gz FIRMWARE_FOLDER

IMAGE: Solo Web Utility's 3dr-solo.tar.gz (Open Solo with the Utility in it; every Solo that got a
Full Install has it in /log/firmware). FIRMWARE_FOLDER: where arducopter_CubeSolo_*.apj and
arducopter_CubeGreen_*.apj are. make-package.py --solo-os takes the result into the controller package.
"""
import glob
import hashlib
import os
import shutil
import sys
import tarfile

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
OUT = os.path.join(REPO, "build", "out", "solo-os")
# The stock parts of the image (Solo Web Utility, tools/stock_reference/boot.md5)
STOCK = {"imx6solo-3dr-1080p.dtb": "69816c0ca44da4fba433fff6ad9fe36e", "uImage": "11b71a56c58be9114d7366b49eea7536",
         "u-boot.imx": "aaa323ce89b32783dd8c35571e6cb486"}
SQUASH = "3dr-solo-imx6solo-3dr-1080p.squashfs"


def md5(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "md5").hexdigest()


def main():
    image, fw = sys.argv[1:]
    with tarfile.open(image) as t:
        files = {m.name.replace("./", ""): m for m in t.getmembers() if m.isfile()}
        assert sorted(files) == sorted(list(STOCK) + [SQUASH]), "not a Solo image: %s" % sorted(files)
        for n, want in STOCK.items():
            assert hashlib.md5(t.extractfile(files[n]).read()).hexdigest() == want, n + " is not Open Solo 4.0.0's"
        assert t.extractfile(files[SQUASH]).read(4) == b"hsqs", "no squashfs"
        assert sum(m.size for m in files.values()) < 88 << 20, "too big for the Solo's system partition"
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    shutil.copyfile(image, OUT + "/3dr-solo.tar.gz")
    names = ["3dr-solo.tar.gz", "update.sh"]
    for cube in ("CubeSolo", "CubeGreen"):
        f = glob.glob(os.path.join(fw, "arducopter_%s_*.apj" % cube))
        assert len(f) == 1, "one firmware for %s expected, found %s" % (cube, f)
        names.append(os.path.basename(f[0]))
        shutil.copyfile(f[0], os.path.join(OUT, names[-1]))
    with open(os.path.join(REPO, "package", "solo-os", "update.sh"), "rb") as a, open(OUT + "/update.sh", "wb") as b:
        b.write(a.read().replace(b"\r\n", b"\n"))
    with open(OUT + "/MANIFEST.md5", "w", newline="\n") as m:
        m.writelines("%s  %s\n" % (md5(os.path.join(OUT, n)), n) for n in names)
    with open(OUT + "/VERSION", "w", newline="\n") as v:
        v.write("Open Solo 4.0.0 (image %s)\n" % md5(image)[:8])
    for n in sorted(os.listdir(OUT)):
        print("%10d  %s" % (os.path.getsize(os.path.join(OUT, n)), n))


if __name__ == "__main__":
    main()