#!/usr/bin/env python3
# extract-payload.py EXE DEPLOY_TO_DRONE.PY OUTDIR   (any OS; needs PyInstaller)
# Takes the files that Solo-NG-Setup.exe installs back out of it, so that the Mac and Android
# setups install byte for byte the same: both packages, the Open Solo 4 images, the Cube firmware
# and Solo Web Utility. Windows' own parts (Python, DLLs) stay behind. deploy_to_drone.py is
# compiled into the exe, so its source comes from Solo Web Utility's repository.
# Writes payload/MD5SUMS, which core.check() compares in the finished programs.
import hashlib
import shutil
import sys
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

DIRS = ("payload", "firmware", "modules", "templates", "static", "bin")


def main(exe, deploy, out):
    out = Path(out)
    if out.exists():
        sys.exit("%s exists already" % out)
    a = CArchiveReader(exe)
    sums = []
    for name in sorted(a.toc):
        rel = name.replace("\\", "/")
        top = rel.split("/")[0]
        if not (top in DIRS if "/" in rel else rel.endswith(".py") or rel == "version.json"):
            continue
        if ".." in rel.split("/") or rel.startswith("/"):
            sys.exit("strange name in the exe: " + rel)
        data = a.extract(name)
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        sums.append((hashlib.md5(data).hexdigest(), rel))
    shutil.copyfile(deploy, out / "deploy_to_drone.py")
    sums.append((hashlib.md5(Path(deploy).read_bytes()).hexdigest(), "deploy_to_drone.py"))
    (out / "payload" / "MD5SUMS").write_bytes("".join("%s  %s\n" % s for s in sums).encode())
    if any(r.endswith(".key") for _, r in sums):
        sys.exit("a radio key is in there")
    print("%d files, %.0f MB, version %s" % (
        len(sums), sum(f.stat().st_size for f in out.rglob("*") if f.is_file()) / 1e6,
        (out / "payload" / "VERSION").read_text().strip()))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__ or "usage: extract-payload.py EXE DEPLOY_TO_DRONE.PY OUTDIR")
    main(*sys.argv[1:])
