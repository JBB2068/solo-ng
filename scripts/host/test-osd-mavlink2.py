#!/usr/bin/env python3
"""The HDMI overlay (build/hdmi_osd) with telemetry in MAVLink2: the same values give the same picture as in
MAVLink1, and other values another one.

    python3 scripts/host/test-osd-mavlink2.py build/hdmi_osd/hdmi_osd [FOLDER for preview pictures]
"""
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time

EXE, OUT = os.path.abspath(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None
BOXES = {"altitude": (30, 590, 190, 690), "speed": (1020, 590, 1180, 690), "battery": (1020, 30, 1250, 66), "heading": (570, 30, 710, 66)}


def x25(data, crc=0xFFFF):
    for b in data:
        t = (b ^ crc) & 0xFF
        t = (t ^ t << 4) & 0xFF
        crc = (crc >> 8 ^ t << 8 ^ t << 3 ^ t >> 4) & 0xFFFF
    return crc


def v1(msgid, extra, pl):
    h = struct.pack("<BBBBB", len(pl), 0, 1, 1, msgid)
    return b"\xfe" + h + pl + struct.pack("<H", x25(bytes([extra]), x25(h + pl)))


def v2(msgid, extra, pl):
    pl = pl.rstrip(b"\0") or b"\0"                      # as ArduPilot sends it
    h = struct.pack("<BBBBBB", len(pl), 0, 0, 0, 1, 1) + struct.pack("<I", msgid)[:3]
    return b"\xfd" + h + pl + struct.pack("<H", x25(bytes([extra]), x25(h + pl)))


def telemetry(mk, volt, alt, speed, hdg):
    return [mk(0, 50, struct.pack("<IBBBBB", 5, 2, 3, 81, 4, 3)),
            mk(1, 124, struct.pack("<IIIHHhHHHHHHb", 0, 0, 0, 0, int(volt * 1000), 0, 0, 0, 0, 0, 0, 0, 77)),
            mk(24, 24, struct.pack("<QiiiHHHHBB", 0, 470000000, 80000000, 0, 80, 0, 0, 0, 3, 14)),
            mk(33, 104, struct.pack("<IiiiihhhH", 0, 470000000, 80000000, 0, alt * 1000, 0, 0, 0, hdg * 100)),
            mk(74, 20, struct.pack("<ffffhH", 0, speed, alt, 0, hdg, 0))]


def picture(name, port, frames):
    """What is on the screen after 4 s of this telemetry."""
    with tempfile.TemporaryDirectory() as t:
        open(t + "/fb", "w").close()
        with open(t + "/irq", "w") as f:
            f.write(" 44: 100 GIC VPU_CODEC_IRQ\n")
        p = subprocess.Popen([EXE, "--fb", t + "/fb", "--alpha", "key", "--extras-port", str(port + 1), "--sniff-port", "0", "--udp", str(port),
                              "--irq-file", t + "/irq", "--settings", "none", "--disable-file", t + "/hidden"],
                             env=dict(os.environ, HDMI_OSD_FAKEFB="16"), stderr=subprocess.DEVNULL)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for _ in range(20):
            time.sleep(0.2)
            for f in frames:
                s.sendto(f, ("127.0.0.1", port))
        time.sleep(0.4)
        d = open(t + "/fb", "rb").read()
        p.kill()
        p.wait()
    px = struct.unpack("<%dH" % (1280 * 720), d[:1280 * 720 * 2])
    if OUT:
        with open(os.path.join(OUT, name + ".ppm"), "wb") as f:
            f.write(b"P6 1280 720 255\n" + b"".join(bytes(((q >> 11) * 8, (q >> 5 & 63) * 4, (q & 31) * 8)) for q in px))
    return {k: [px[y * 1280 + x] for y in range(b[1], b[3]) for x in range(b[0], b[2])] for k, b in BOXES.items()}


a = picture("v1", 24700, telemetry(v1, 15.0, 42, 7.5, 90))
b = picture("v2", 24710, telemetry(v2, 15.0, 42, 7.5, 90))
c = picture("v2-other", 24720, telemetry(v2, 11.0, 17, 3.0, 200))
none = picture("nothing", 24730, [])
bad = 0
for k in BOXES:
    for what, ok in (("MAVLink2 shows the same as MAVLink1", a[k] == b[k]), ("other values, other picture", b[k] != c[k]),
                     ("not the picture without telemetry", b[k] != none[k])):
        bad += not ok
        print("%s  %s: %s" % ("ok  " if ok else "FAIL", k, what))
print("%d failed" % bad)
sys.exit(bad != 0)
