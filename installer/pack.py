# pack.py   keeps the setup programs small: the Open Solo 4 images of the Solo and the controller
# are nearly the same, so only the controller's is stored whole.
#   make(root)      when a setup is built: firmware/3dr-solo.tar.gz becomes firmware/3dr-solo.delta
#                   (what is different from the controller's image), and files that are there twice are
#                   stored once, with the second place listed in payload/COPIES.
#   restore(root)   in the setup, before an update: puts both back and checks them.
# The tar inside comes back byte for byte. Its .gz shell is a plain one (stored, not packed: the image
# is packed already), so it is the same on every computer and its checksum is known beforehand.
import gzip
import hashlib
import json
import lzma
import os
import shutil
import struct
import tempfile
import zlib

SOLO, CTRL = "3dr-solo.tar.gz", "3dr-controller.tar.gz"
DELTA = "3dr-solo.delta"
OP = struct.Struct("<III")           # new bytes, then where to copy from in the controller's tar, how many
BLOCK = 65535                        # the longest stored block in a .gz


class Damaged(Exception):
    pass


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


class Shell(object):
    """Writes a .gz with its content as it is."""
    def __init__(self, f):
        self.f, self.buf, self.crc, self.n = f, bytearray(), 0, 0
        self.md5, self.inside = hashlib.md5(), hashlib.md5()
        self._out(b"\x1f\x8b\x08\0\0\0\0\0\0\x03")

    def _out(self, b):
        self.f.write(b)
        self.md5.update(b)

    def _block(self, data, last):
        self._out(struct.pack("<BHH", last, len(data), len(data) ^ 0xffff))
        self._out(data)

    def write(self, data):
        self.crc, self.n = zlib.crc32(data, self.crc), self.n + len(data)
        self.inside.update(data)
        self.buf += data
        at = 0
        while len(self.buf) - at > BLOCK:
            self._block(bytes(self.buf[at:at + BLOCK]), 0)
            at += BLOCK
        del self.buf[:at]

    def end(self):
        self._block(bytes(self.buf), 1)
        self._out(struct.pack("<II", self.crc & 0xffffffff, self.n & 0xffffffff))


def _exactly(f, n):
    data = f.read(n)
    if len(data) != n:
        raise Damaged("%s is too short" % DELTA)
    return data


def _move(src, n, out):
    while n:
        data = _exactly(src, min(n, 1 << 20))
        out.write(data)
        n -= len(data)


def restore(root, out=None):
    """Puts the stored-once files back into root (or into the folder out). Returns where they are."""
    out = out or root
    copies = os.path.join(root, "payload", "COPIES")
    if os.path.isfile(copies):
        with open(copies) as f:
            for line in f:
                h, dst, src = line.rstrip("\n").split("  ")
                to = os.path.join(out, dst)
                if not os.path.isdir(os.path.dirname(to)):
                    os.makedirs(os.path.dirname(to))
                if not os.path.isfile(to):
                    shutil.copyfile(os.path.join(root, src), to)
                if md5(to) != h:
                    os.remove(to)
                    raise Damaged(src + " is damaged")
    fw = os.path.join(root, "firmware")
    delta = os.path.join(fw, DELTA)
    if not os.path.isfile(delta):
        return out                   # not packed
    with open(os.path.join(fw, SOLO + ".md5")) as f:
        want = f.read().split()[0].lower()
    to = os.path.join(out, "firmware", SOLO)
    if os.path.isfile(to):           # from the last try
        if md5(to) == want:
            return out
        os.remove(to)
    if not os.path.isdir(os.path.dirname(to)):
        os.makedirs(os.path.dirname(to))
    part = to + ".part"
    try:
        with tempfile.TemporaryFile(dir=os.path.dirname(to)) as ctrl, lzma.open(delta) as d, open(part, "wb") as f:
            with gzip.open(os.path.join(fw, CTRL)) as z:
                shutil.copyfileobj(z, ctrl, 1 << 20)
            head = json.loads(d.readline().decode())
            ops = _exactly(d, head["pieces"] * OP.size)
            shell = Shell(f)
            for new, at, n in OP.iter_unpack(ops):
                _move(d, new, shell)
                ctrl.seek(at)
                _move(ctrl, n, shell)
            _move(d, head["rest"], shell)
            shell.end()
        if shell.inside.hexdigest() != head["tar"] or shell.md5.hexdigest() != want or md5(part) != want:
            raise Damaged("the rebuilt %s is not right" % SOLO)
        os.rename(part, to)
    except (EOFError, lzma.LZMAError, zlib.error, gzip.BadGzipFile, ValueError, KeyError) as e:
        raise Damaged("%s: %s" % (type(e).__name__, e))
    finally:
        if os.path.isfile(part):
            os.remove(part)
    return out


def _pieces(new, old):
    """(pieces that are also in old, the bytes that are not)"""
    k, at = 64, {}
    for i in range(0, len(old) - k, k):
        at.setdefault(old[i:i + k], i)
    ops, rest, p, start, n = [], bytearray(), 0, 0, len(new)
    while p < n - k:
        j = at.get(new[p:p + k])
        if j is None:
            p += 1
            continue
        a, b, e, f = p, j, p + k, j + k
        while a > start and b > 0 and new[a - 1] == old[b - 1]:
            a, b = a - 1, b - 1
        while e + 4096 <= n and new[e:e + 4096] == old[f:f + 4096]:
            e, f = e + 4096, f + 4096
        while e < n and f < len(old) and new[e] == old[f]:
            e, f = e + 1, f + 1
        ops.append((a - start, b, e - a))
        rest += new[start:a]
        p = start = e
    rest += new[start:]
    return ops, rest, n - start


def make(root):
    """Packs a folder of extract-payload.py or make-setup-exe.py. Does nothing the second time."""
    fw = os.path.join(root, "firmware")
    solo, sums = os.path.join(fw, SOLO), os.path.join(root, "payload", "MD5SUMS")
    if os.path.isfile(os.path.join(fw, DELTA)):
        return
    with open(solo + ".md5") as f:
        if f.read().split()[0].lower() != md5(solo):
            raise Damaged(SOLO + " is damaged")
    with gzip.open(solo) as f:
        new = f.read()
    with gzip.open(os.path.join(fw, CTRL)) as f:
        old = f.read()
    ops, rest, end = _pieces(new, old)
    head = {"tar": hashlib.md5(new).hexdigest(), "pieces": len(ops), "rest": end}
    with lzma.open(os.path.join(fw, DELTA), "wb", preset=9) as f:
        f.write(json.dumps(head, sort_keys=True).encode() + b"\n" + b"".join(OP.pack(*o) for o in ops) + bytes(rest))
    with open(os.devnull, "wb") as f:
        shell = Shell(f)
        shell.write(new)
        shell.end()
    os.remove(solo)
    with open(solo + ".md5", "wb") as f:
        f.write(("%s  %s\n" % (shell.md5.hexdigest(), SOLO)).encode())
    # the builds that are always offered are often the newest ones too
    lines, prot = [], os.path.join(fw, "protected")
    first = {md5(os.path.join(fw, n)): n for n in sorted(os.listdir(fw)) if n.endswith(".apj")}
    for n in sorted(os.listdir(prot)) if os.path.isdir(prot) else []:
        h = md5(os.path.join(prot, n))
        if h in first:
            lines.append("%s  firmware/protected/%s  firmware/%s\n" % (h, n, first[h]))
            os.remove(os.path.join(prot, n))
    with open(os.path.join(root, "payload", "COPIES"), "wb") as f:
        f.write("".join(lines).encode())
    if os.path.isfile(sums):
        os.remove(sums)
        found = []
        for cur, _, names in os.walk(root):
            found += [os.path.relpath(os.path.join(cur, n), root).replace(os.sep, "/") for n in names]
        with open(sums, "wb") as f:
            f.write("".join("%s  %s\n" % (md5(os.path.join(root, n)), n) for n in sorted(found)).encode())
    restored = tempfile.mkdtemp()
    try:
        restore(root, restored)      # the proof
        with gzip.open(os.path.join(restored, "firmware", SOLO)) as f:
            if f.read() != new:
                raise Damaged("the rebuilt tar is different")
    finally:
        shutil.rmtree(restored)
