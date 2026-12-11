#!/usr/bin/env python3
# get-opensolo.py ZIP   (PC, run from the repo root)
# Takes the Open Solo 4.0.0 controller image out of "Open Solo 4.0.0 Clean Install
# (Controller).zip" into build/out/firmware/, for setup-controller.ps1.
import hashlib
import sys
import zipfile
from pathlib import Path

MD5 = "5dc6ebaca3776cd4d23d5384861ac0ae"
NAME = "3dr-controller.tar.gz"


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: get-opensolo.py ZIP")
    with zipfile.ZipFile(sys.argv[1]) as z:
        names = [n for n in z.namelist() if n.rsplit("/", 1)[-1] == NAME]
        if len(names) != 1:
            sys.exit("no %s in that zip: is it the controller package?" % NAME)
        data = z.read(names[0])
    if hashlib.md5(data).hexdigest() != MD5:
        sys.exit("not the Open Solo 4.0.0 image (wrong checksum)")
    out = Path("build/out/firmware")
    out.mkdir(parents=True, exist_ok=True)
    (out / NAME).write_bytes(data)
    print("%s  %d MB  md5 OK" % ((out / NAME).as_posix(), len(data) // 1000000))


if __name__ == "__main__":
    main()
