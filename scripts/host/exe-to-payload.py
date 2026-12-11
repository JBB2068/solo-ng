#!/usr/bin/env python3
# exe-to-payload.py EXE OUT.zip   (any computer, Python 3; reads, runs nothing from the exe)
# Turns a released Solo-NG-Setup.exe (PyInstaller one-file) into the payload zip that
# make-setup-mac.py builds the Mac setup from: the same files make-setup-exe.py --bundle writes,
# so the Mac setup carries exactly what the Windows one of that release does. Solo Web Utility's
# deploy_to_drone module is only in the exe as Python bytecode: it goes in as py/deploy_to_drone.pyc,
# which is why the Mac build must use the same Python version (printed, and in PYVER inside the zip).
import marshal
import struct
import sys
import zipfile
import zlib

MAGIC = b"MEI\x0c\x0b\x0a\x0b\x0e"
SKIP = ("_tcl_data/", "_tk_data/", "tcl8/", "tcl/", "tk/", "base_library.zip", "certifi/", "PyInstaller/", "nacl/")
WANT_PY = "deploy_to_drone"


def carchive(data):
    pos = data.rfind(MAGIC)
    if pos < 0:
        sys.exit("not a PyInstaller archive")
    alen, toc_off, toc_len, pyver = struct.unpack("!iiii", data[pos + 8:pos + 24])
    start = pos + 88 - alen          # cookie: 24 bytes + 64-byte name of the Python library
    toc, i = data[start + toc_off:start + toc_off + toc_len], 0
    while i < len(toc):
        elen, off, clen, ulen, flag, typ = struct.unpack("!iiiiBc", toc[i:i + 18])
        name = toc[i + 18:i + elen].rstrip(b"\0").decode("utf-8").replace("\\", "/")
        i += elen
        blob = data[start + off:start + off + clen]
        yield name, typ, (zlib.decompress(blob) if flag else blob), pyver


def pyz_module(blob, want):
    """One module's bytecode out of PYZ-00.pyz (PyInstaller 5/6 layout)."""
    if blob[:4] != b"PYZ\0":
        sys.exit("unknown PYZ")
    magic = blob[4:8]
    (toc_pos,) = struct.unpack("!i", blob[8:12])
    toc = marshal.loads(blob[toc_pos:])
    toc = dict(toc) if isinstance(toc, list) else toc
    entry = toc.get(want)
    if not entry:
        sys.exit("%s is not in the exe" % want)
    ispkg, pos, length = entry[-3:] if len(entry) >= 3 else (0,) + tuple(entry)
    code = zlib.decompress(blob[pos:pos + length])
    return magic + b"\0" * 12 + code          # a .pyc: magic, flags, (no) date and size, code


def main():
    exe, out = sys.argv[1], sys.argv[2]
    with open(exe, "rb") as f:
        data = f.read()
    n, pyver, mod = 0, None, None
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, typ, blob, pyver in carchive(data):
            if typ == b"z":                         # the PYZ
                mod = pyz_module(blob, WANT_PY)
                continue
            # data files (typecode x, or b in newer PyInstaller); not Windows libraries or package metadata
            if typ not in (b"x", b"b") or name.startswith(SKIP) or name.lower().endswith((".dll", ".pyd")) \
                    or ".dist-info/" in name:
                continue
            if name.startswith("/") or ".." in name.split("/"):
                sys.exit("bad name in the exe: " + name)
            z.writestr(name, blob)
            n += 1
        if not mod:
            sys.exit("no PYZ in the exe")
        z.writestr("py/%s.pyc" % WANT_PY, mod)
        ver = "%d.%d" % (pyver // 100, pyver % 100) if pyver >= 100 else "%d.%d" % (pyver // 10, pyver % 10)
        z.writestr("PYVER", ver + "\n")
        names = z.namelist()
    for need in ("payload/VERSION", "payload/controller.tar.gz", "payload/solo.tar.gz", "firmware/3dr-solo.tar.gz",
                 "firmware/3dr-controller.tar.gz", "version.json"):
        if need not in names:
            sys.exit("the exe has no " + need)
    print("%s: %d files, deploy_to_drone bytecode for Python %s" % (out, n, ver))


if __name__ == "__main__":
    main()
