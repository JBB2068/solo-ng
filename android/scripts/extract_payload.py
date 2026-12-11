#!/usr/bin/env python3
"""Pull payload/* (the Solo-NG packages) out of Solo-NG-Setup.exe, a PyInstaller one-file exe.
Usage: extract_payload.py EXE OUTDIR. The Android app carries the very same packages as the
Windows Setup.exe of the same release; they are built on the PC (make-package.py), not in CI."""
import os, struct, sys, zlib
MAGIC = b"MEI\x0c\x0b\x0a\x0b\x0e"
WANT = {"VERSION", "controller.tar.gz", "solo.tar.gz", "cube-info.py"}
exe, out = sys.argv[1], sys.argv[2]
data = open(exe, "rb").read()
pos = data.rfind(MAGIC)
if pos < 0:
    sys.exit("not a PyInstaller archive")
# cookie: magic, len, toc offset, toc len, pyver, (pylib name 64)
alen, toc_off, toc_len, pyver = struct.unpack("!iiii", data[pos + 8:pos + 24])
start = pos + 88 - alen                  # PyInstaller 2.1+ cookie: 24 bytes + 64-byte libpython name
toc = data[start + toc_off:start + toc_off + toc_len]
i, found = 0, 0
os.makedirs(out, exist_ok=True)
while i < len(toc):
    elen, off, clen, ulen, flag, typ = struct.unpack("!iiiiBc", toc[i:i + 18])
    name = toc[i + 18:i + elen].rstrip(b"\0").decode("utf-8")
    i += elen
    name = name.replace("\\", "/")
    if not name.startswith("payload/"):
        continue
    blob = data[start + off:start + off + clen]
    if flag:
        blob = zlib.decompress(blob)
    base = os.path.basename(name)
    if base not in WANT:
        continue
    with open(os.path.join(out, base), "wb") as f:
        f.write(blob)
    found += 1
    print(base, len(blob))
if found != len(WANT):
    sys.exit("the exe has only %d of the %d payload files" % (found, len(WANT)))
