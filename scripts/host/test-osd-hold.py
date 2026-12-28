#!/usr/bin/env python3
"""hdmi_osd --hold: the Solo goes away and comes back (Linux; build/hdmi_osd: make hdmi_osd).

    python3 scripts/host/test-osd-hold.py PATH/TO/hdmi_osd [FOLDER for preview pictures]

A file stands in for the screen (HDMI_OSD_FAKEFB) and another for /proc/interrupts.
"""
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "target-root/opt/solo-openipc/bin"))
EXE = os.path.abspath(sys.argv[1])
OUT = sys.argv[2] if len(sys.argv) > 2 else None
T = tempfile.mkdtemp()
KEY, BLUE = 0xF81F, 0x001F
PORT = 24592


def x25(data, crc=0xFFFF):
    for b in data:
        t = (b ^ crc) & 0xFF
        t = (t ^ t << 4) & 0xFF
        crc = (crc >> 8 ^ t << 8 ^ t << 3 ^ t >> 4) & 0xFFFF
    return crc


def frame(msgid, extra, pl):
    h = struct.pack("<BBBBB", len(pl), 0, 1, 1, msgid)
    return b"\xfe" + h + pl + struct.pack("<H", x25(bytes([extra]), x25(h + pl)))


class Solo(threading.Thread):
    """Telemetry and decoder interrupts, each on or off."""
    def __init__(self):
        threading.Thread.__init__(self, daemon=True)
        self.tel = self.vid = False
        self.volt, self.n = 15.0, 100
        self.tick()

    def tick(self):
        with open(T + "/irq.new", "w") as f:
            f.write(" 44: %d GIC VPU_CODEC_IRQ\n" % self.n)
        os.rename(T + "/irq.new", T + "/irq")

    def run(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while True:
            if self.vid:
                self.n += 10
                self.tick()
            if self.tel:
                s.sendto(frame(0, 50, struct.pack("<IBBBBB", 5, 2, 3, 209, 4, 3)), ("127.0.0.1", PORT))
                s.sendto(frame(1, 124, struct.pack("<IIIHHhHHHHHHb", 0, 0, 0, 0, int(self.volt * 1000), -1, 0, 0, 0, 0, 0, 0, -1)), ("127.0.0.1", PORT))
                s.sendto(frame(74, 20, struct.pack("<ffffhH", 0, 7.5, 42, 0.1, 90, 40)), ("127.0.0.1", PORT))
                s.sendto(frame(33, 104, struct.pack("<IiiiihhhH", 0, 470000000, 80000000, 0, 42000, 0, 0, 0, 9000)), ("127.0.0.1", PORT))
            time.sleep(0.2)


def screen():
    d = open(T + "/fb", "rb").read()
    return struct.unpack("<%dH" % (1280 * 720), d[:1280 * 720 * 2])


def area(px, x0, y0, x1, y1):
    return [px[y * 1280 + x] for y in range(y0, y1) for x in range(x0, x1)]


def red(px):
    return sum(1 for p in area(px, 400, 96, 880, 146) if 17 <= p >> 11 <= 24 and (p >> 5 & 63) < 12 and (p & 31) < 6) > 2000


def save(name, px):
    if OUT:
        with open(os.path.join(OUT, name + ".ppm"), "wb") as f:
            f.write(b"P6 1280 720 255\n" + b"".join(bytes(((p >> 11) * 8, (p >> 5 & 63) * 4, (p & 31) * 8)) for p in px))


bad = 0


def check(name, ok):
    global bad
    bad += not ok
    print(("ok    " if ok else "FAIL  ") + name)


def start(*more):
    open(T + "/fb", "w").close()
    return subprocess.Popen([EXE, "--fb", T + "/fb", "--alpha", "key", "--extras-port", "24593", "--sniff-port", "0", "--udp", str(PORT),
                             "--irq-file", T + "/irq", "--settings", "none", "--disable-file", T + "/hidden", "--splash", T + "/splash"] + list(more),
                            env=dict(os.environ, HDMI_OSD_FAKEFB="16"), stderr=subprocess.DEVNULL)


def main():
    with open(T + "/splash", "wb") as f:
        f.write(struct.pack("<H", BLUE) * (1280 * 720))        # a plain colour is the start-up picture here
    solo = Solo()
    solo.start()
    boxes = {"altitude": (30, 590, 190, 690), "speed": (1020, 590, 1180, 690), "battery": (1020, 30, 1250, 66), "heading": (570, 30, 710, 66)}
    cut = lambda px: {k: area(px, *v) for k, v in boxes.items()}

    p = start("--hold")
    time.sleep(2.5)
    px = screen()
    check("before the first video: the start-up picture, no label", px[360 * 1280 + 300] == BLUE and not red(px))
    solo.tel = solo.vid = True
    time.sleep(3)
    live = screen()
    save("live", live)
    check("video runs: see-through, no label", live[360 * 1280 + 300] == KEY and not red(live))
    solo.tel = solo.vid = False
    time.sleep(6.5)
    lost = screen()
    save("lost", lost)
    check("Solo gone: the last picture is not covered", lost[360 * 1280 + 300] == KEY)
    check("Solo gone: red label", red(lost))
    for k in boxes:
        check("Solo gone: %s as before" % k, cut(lost)[k] == cut(live)[k])
    open(T + "/hidden", "w").close()
    time.sleep(1.5)
    check("overlay hidden by the pilot: the label shows all the same", red(screen()))
    os.unlink(T + "/hidden")
    time.sleep(1.2)
    check("the time on the label runs", area(screen(), 400, 96, 880, 146) != area(lost, 400, 96, 880, 146))
    solo.tel = solo.vid = True
    solo.volt = 11.0
    time.sleep(3)
    back = screen()
    check("Solo back: no label, see-through, new battery value", not red(back) and back[360 * 1280 + 300] == KEY and cut(back)["battery"] != cut(live)["battery"])
    solo.vid = False
    time.sleep(3)
    v = screen()
    save("video_lost", v)
    check("only the video gone: label", red(v))
    solo.vid, solo.tel = True, False
    time.sleep(4.5)
    v = screen()
    save("telemetry_lost", v)
    check("only the telemetry gone: label", red(v))
    check("still running", p.poll() is None)
    p.kill()
    p.wait()

    solo.tel = solo.vid = True
    p = start()                                                # without --hold (camera mode): as it was
    time.sleep(3)
    check("without --hold: video runs", screen()[360 * 1280 + 300] == KEY)
    solo.tel = solo.vid = False
    time.sleep(4.5)
    px = screen()
    check("without --hold: the start-up picture, no label", px[360 * 1280 + 300] == BLUE and not red(px))
    p.kill()
    p.wait()
    print("%d failed" % bad)
    return bad


sys.exit(main())