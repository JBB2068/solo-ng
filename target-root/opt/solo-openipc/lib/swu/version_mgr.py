#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Version Management for 3DR Solo Web Utility.
Tracks and increments version starting at 1.0.1 with 0.0.1 increments per iteration.
Compatible with Python 2.7 and Python 3.x.
"""

import os
import re
import json
import time
import zlib
import struct
import tarfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VERSION_FILE = os.path.join(BASE_DIR, "version.json")

INITIAL_VERSION = "1.0.28"


def parse_version(ver_str):
    """Parse 'major.minor.patch' into a tuple of ints."""
    try:
        parts = [int(p) for p in ver_str.strip().lstrip("v").split(".")]
        while len(parts) < 3:
            parts.append(0)
        return parts[0], parts[1], parts[2]
    except Exception:
        return 1, 0, 1


def format_version(major, minor, patch):
    return "%d.%d.%d" % (major, minor, patch)


def get_version_info():
    """Retrieve current version details."""
    if not os.path.exists(VERSION_FILE):
        info = {
            "version": INITIAL_VERSION,
            "iteration": 1,
            "updated_at": int(time.time()),
            "changelog": [
                {"version": INITIAL_VERSION, "date": time.strftime("%Y-%m-%d %H:%M:%S"), "description": "Initial Release of 3DR Solo Web Utility (Open Solo 4.7.2 & Flashing Manager)."}
            ]
        }
        save_version_info(info)
        return info

    try:
        with open(VERSION_FILE, "r") as f:
            return json.load(f)
    except Exception:
        info = {
            "version": INITIAL_VERSION,
            "iteration": 1,
            "updated_at": int(time.time()),
            "changelog": []
        }
        save_version_info(info)
        return info


def save_version_info(info):
    """Persist version info to version.json."""
    with open(VERSION_FILE, "w") as f:
        json.dump(info, f, indent=2)


def get_version():
    """Get current version string."""
    return get_version_info().get("version", INITIAL_VERSION)


def increment_version(description="Iteration update"):
    """Increment version by 0.0.1 (patch increment)."""
    info = get_version_info()
    cur_ver = info.get("version", INITIAL_VERSION)
    major, minor, patch = parse_version(cur_ver)
    
    new_patch = patch + 1
    new_ver = format_version(major, minor, new_patch)
    iteration = info.get("iteration", 1) + 1
    
    info["version"] = new_ver
    info["iteration"] = iteration
    info["updated_at"] = int(time.time())
    
    changelog = info.get("changelog", [])
    changelog.append({
        "version": new_ver,
        "iteration": iteration,
        "date": time.strftime("%Y-%m-%d %H:%M:%S"),
        "description": description
    })
    info["changelog"] = changelog
    
    save_version_info(info)
    return new_ver, iteration


# ---------------------------------------------------------------------------
# Open Solo version and the MAVLink version that goes with it
#
# Open Solo 4.1.0 handles MAVLink 2 end to end. Everything older (Open Solo 4.0.0 and 3DR's own
# software) only understands MAVLink 1, so there the Cube must send MAVLink 1 to the Solo (SERIAL1)
# and to the Solo gimbal (SERIAL4). All code that needs SERIAL1_PROTOCOL / SERIAL4_PROTOCOL asks here.
# ---------------------------------------------------------------------------
OPEN_SOLO_VERSION_FILE = "/VERSION"        # first line, e.g. "4.1.0"
MAVLINK2_OPEN_SOLO = (4, 1, 0)             # first Open Solo version with MAVLink 2
SOLO_IMAGE_SQUASHFS = "3dr-solo-imx6solo-3dr-1080p.squashfs"


def parse_open_solo_version(text):
    """Version tuple from the first line of a /VERSION file ("4.1.0" -> (4, 1, 0)), or None."""
    if text is None:
        return None
    if isinstance(text, bytes) and not isinstance(text, str):
        text = text.decode("utf-8", "replace")
    lines = text.splitlines()
    m = re.match(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?(?![\d.])", lines[0]) if lines else None
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def read_open_solo_version(path=None):
    """Version tuple of the Open Solo this utility runs on, or None if /VERSION is unreadable."""
    try:
        with open(path or OPEN_SOLO_VERSION_FILE, "rb") as f:
            return parse_open_solo_version(f.read(4096))
    except Exception:
        return None


def mavlink_protocol_for(version):
    """SERIALn_PROTOCOL value for a Solo on this Open Solo version: 2 (MAVLink 2) from 4.1.0,
    1 (MAVLink 1) for anything older or unknown (None)."""
    return 2 if version and tuple(version) >= MAVLINK2_OPEN_SOLO else 1


def solo_mavlink_protocol():
    """mavlink_protocol_for() the Open Solo that is running now."""
    return mavlink_protocol_for(read_open_solo_version())


def format_open_solo_version(version):
    return ".".join("%d" % n for n in version) if version else "unknown"


def _squashfs_root_file(f, name):
    """Content of the small regular file /<name> in the gzip SquashFS 4.0 image open in f.
    The Solo has no unsquashfs. Reads the tables at the end once, then the one data block."""
    sb = struct.unpack("<5I6H8Q", f.read(96))
    magic, frag_count, compressor, major = sb[0], sb[4], sb[5], sb[9]
    root_ref, bytes_used, inode_tbl, dir_tbl, frag_tbl = sb[11], sb[12], sb[15], sb[16], sb[17]
    if magic != 0x73717368 or compressor != 1 or major != 4:
        raise ValueError("not a gzip SquashFS 4.0 image")
    if not 0 < bytes_used - inode_tbl < 64 * 1024 * 1024:
        raise ValueError("bad SquashFS tables")
    f.seek(inode_tbl)
    tail = f.read(bytes_used - inode_tbl)

    def meta(table, block, offset, length):
        """length bytes of a metadata table, from byte `offset` of the block at table + block"""
        pos = table + block - inode_tbl
        out = b""
        while len(out) < offset + length:
            size = struct.unpack("<H", tail[pos:pos + 2])[0]
            raw = tail[pos + 2:pos + 2 + (size & 0x7fff)]
            out += raw if size & 0x8000 else zlib.decompress(raw)
            pos += 2 + (size & 0x7fff)
        return out[offset:offset + length]

    def inode(ref, fmt):
        return struct.unpack(fmt, meta(inode_tbl, ref >> 16, ref & 0xffff, struct.calcsize(fmt)))

    kind = inode(root_ref, "<H")[0]
    if kind == 1:
        start, _links, size, offset = inode(root_ref, "<16xIIHH")
    elif kind == 8:
        _links, size, start, _parent, _count, offset = inode(root_ref, "<16xIIIIHH")
    else:
        raise ValueError("bad root inode")
    listing = meta(dir_tbl, start, offset, size - 3)
    want = name.encode("ascii")
    ref = None
    pos = 0
    while pos < len(listing) and ref is None:
        count, block, _ino = struct.unpack("<III", listing[pos:pos + 12])
        pos += 12
        for _ in range(count + 1):
            ioff, _d, _t, nlen = struct.unpack("<HhHH", listing[pos:pos + 8])
            if listing[pos + 8:pos + 9 + nlen] == want:
                ref = (block << 16) | ioff
            pos += 9 + nlen
    if ref is None:
        raise ValueError("/%s is not in the image" % name)
    kind = inode(ref, "<H")[0]
    if kind == 2:
        start, frag, offset, size = inode(ref, "<16xIIII")
        sizes_at = 32
    elif kind == 9:
        start, size, _sparse, _links, frag, offset, _xattr = inode(ref, "<16xQQQIIII")
        sizes_at = 56
    else:
        raise ValueError("/%s is not a regular file" % name)
    if size > 65536:
        raise ValueError("/%s is too big" % name)
    if frag != 0xffffffff:                  # the usual case: a small file inside a shared block
        if frag >= frag_count:
            raise ValueError("bad fragment")
        at = frag_tbl - inode_tbl + 8 * (frag // 512)
        blk = struct.unpack("<Q", tail[at:at + 8])[0]
        start, csize = struct.unpack("<QI", meta(blk, 0, 16 * (frag % 512), 12))
    else:
        offset = 0
        csize = struct.unpack("<I", meta(inode_tbl, ref >> 16, (ref & 0xffff) + sizes_at, 4))[0]
    f.seek(start)
    data = f.read(csize & 0xffffff)
    if not csize & 0x1000000:
        data = zlib.decompress(data)
    return data[offset:offset + size]


def read_image_open_solo_version(tar_path):
    """Version tuple of the Open Solo inside a 3dr-solo.tar.gz (its rootfs /VERSION), or None."""
    try:
        tar = tarfile.open(tar_path, "r:gz")
        try:
            for member in tar:
                if os.path.basename(member.name) == SOLO_IMAGE_SQUASHFS:
                    return parse_open_solo_version(_squashfs_root_file(tar.extractfile(member), "VERSION"))
        finally:
            tar.close()
    except Exception:
        pass
    return None


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] in ["--inc", "-i", "inc"]:
        desc = sys.argv[2] if len(sys.argv) > 2 else "Manual version bump"
        v, it = increment_version(desc)
        print("[*] Version bumped to: %s (Iteration %d)" % (v, it))
    else:
        print("[*] Current Version: %s (Iteration %d)" % (get_version(), get_version_info().get("iteration", 1)))
