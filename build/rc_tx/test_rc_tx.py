#!/usr/bin/env python3
"""Tests for rc_tx (the C stick sender) against rc_bridge.py's own RcMapper.

    python3 test_rc_tx.py ./rc_tx

Runs rc_tx on free local ports at normal priority (--prio 0), feeds it stm32-style stick
frames and plans made by RcMapper.plan(), and checks every override it sends against
RcMapper.channels() for the same frame, plus timing, staleness, forwarding and bad input.
"""
import math
import os
import random
import socket
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.path.join(HERE, "..", "..", "target-root", "opt", "solo-openipc", "bin", "rc_bridge.py")


def load_bridge():
    """rc_bridge.py is Python 2; RcMapper and the config defaults read fine under 3."""
    src = open(BRIDGE).read()
    start = src.index("class RcMapper(object):")
    end = src.index("# ---------------------------------------------------------------- mode buttons")
    # the controller runs Python 2, whose round() goes half away from zero (3 rounds to even)
    ns = {"UINT16_MAX": 65535, "round": lambda v: math.floor(v + 0.5) if v >= 0 else math.ceil(v - 0.5)}
    exec(src[start:end], ns)
    dstart = src.index("DEFAULTS = {")
    dend = src.index("\n}\n", dstart) + 3
    exec(src[dstart:dend], ns)
    return ns["RcMapper"], ns["DEFAULTS"]


RcMapper, DEFAULTS = load_bridge()


def x25(data, crc=0xFFFF):
    for b in data:
        t = b ^ (crc & 0xFF)
        t = (t ^ (t << 4)) & 0xFF
        crc = ((crc >> 8) ^ (t << 8) ^ (t << 3) ^ (t >> 4)) & 0xFFFF
    return crc


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def frame(raw, seq=0):
    return struct.pack("<QH8H", int(time.time() * 1e6), seq, *raw)


def parse_override(f):
    assert f[0] == 0xFE and f[1] == 18 and f[5] == 70, f[:6]
    crc = x25(f[1:24] + bytes([124]))
    assert struct.unpack("<H", f[24:26])[0] == crc, "bad CRC"
    ch = struct.unpack("<8H", f[6:22])
    return f[2], f[3], f[4], ch, f[22], f[23]


class Rig(object):
    def __init__(self, exe):
        self.ports = dict(inp=free_port(), out=free_port(), fwd=free_port(), ctl=free_port())
        self.out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.out.bind(("127.0.0.1", self.ports["out"]))
        self.fwd = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.fwd.bind(("127.0.0.1", self.ports["fwd"]))
        self.tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.status = os.path.join(tempfile.mkdtemp(), "rctx.status")
        self.p = subprocess.Popen([exe, "--in", str(self.ports["inp"]), "--out", str(self.ports["out"]),
                                   "--fwd", str(self.ports["fwd"]), "--ctl", str(self.ports["ctl"]),
                                   "--status", self.status, "--prio", "0"],
                                  stderr=subprocess.PIPE)
        time.sleep(0.2)

    def send_stick(self, raw, seq=0):
        self.tx.sendto(frame(raw, seq), ("127.0.0.1", self.ports["inp"]))

    def send_plan(self, text):
        self.tx.sendto(text.encode(), ("127.0.0.1", self.ports["ctl"]))

    def recv_out(self, timeout=0.5):
        self.out.settimeout(timeout)
        try:
            return self.out.recv(256)
        except socket.timeout:
            return None

    def drain(self, sock):
        sock.settimeout(0.0)
        n = 0
        try:
            while True:
                sock.recv(256)
                n += 1
        except (BlockingIOError, socket.timeout):
            pass
        return n

    def close(self):
        self.p.terminate()
        self.p.wait(3)


def plan_text(m, cfg, centre=False, tsys=1, tcomp=1):
    return "P %d %d %d %d %d %d %d %d %s" % (tsys, tcomp, int(cfg["GCS_SYSID"]), int(cfg["GCS_COMPID"]),
                                            int(cfg["RC_STALE_MS"]), int(float(cfg["RC_RATE_HZ"])),
                                            m.lo, m.hi, " ".join(m.plan(centre)))


def cfg_with(**kw):
    c = dict(DEFAULTS)
    c.update(kw)
    return c


FAILED = []


def check(name, cond, info=""):
    print("%s  %s%s" % ("ok   " if cond else "FAIL ", name, (": " + str(info)) if (info and not cond) else ""))
    if not cond:
        FAILED.append(name)


def same_as_python(rig):
    rnd = random.Random(7)
    configs = [
        cfg_with(),
        cfg_with(RC_REVERSE="2 4", RC_TRIM="10 -20 0 5 0 0 0 -7", RC_SCALE="80 120 100 95 100 100 100 50"),
        cfg_with(RC_MAP="throttle yaw 1700 pitch release paddle mode roll", RC_MIN="900", RC_MAX="2100",
                 RC_SCALE="100 100 63 100 100 77 100 133", RC_TRIM="0 3 -3 1 0 0 0 0"),
    ]
    bad = []
    n = 0
    for ci, cfg in enumerate(configs):
        m = RcMapper(cfg)
        for case in range(4):
            m.mode_slot = case % 3
            m.btn_ch = {3: 1900} if case == 3 else {}
            centre = case == 2
            rig.send_plan(plan_text(m, cfg, centre))
            time.sleep(0.03)
            rig.drain(rig.out)
            for k in range(60):
                raw = [rnd.randint(1000, 2000) for _ in range(4)] + [1000, rnd.randint(1000, 2000),
                       rnd.choice([1000, 2000]), rnd.randint(0, 1000)]
                if k < 6:
                    raw[:4] = [1500 + d for d in (1, -1, 2, -3)]     # around half steps
                rig.send_stick(raw, k)
                f = rig.recv_out(0.3)
                if f is None:
                    bad.append(("no override", ci, case, raw))
                    continue
                _, sysid, compid, ch, ts, tc = parse_override(f)
                want = m.channels(raw[:1] + [1500, 1500] + raw[3:] if centre else raw)
                n += 1
                if list(ch) != list(want) or sysid != 255 or compid != 190 or (ts, tc) != (1, 1):
                    bad.append((ci, case, raw, list(ch), want))
                rig.drain(rig.out)
    check("every override equals RcMapper.channels() (%d frames, 3 maps, modes, button channel, menu)" % n,
          not bad, bad[:3])


def timing(rig):
    cfg = cfg_with()
    m = RcMapper(cfg)
    rig.send_plan(plan_text(m, cfg))
    time.sleep(0.05)
    rig.drain(rig.out)
    t0 = time.time()
    rig.send_stick([1500, 1600, 1500, 1500, 1000, 1500, 1000, 500])
    f = rig.recv_out(0.2)
    check("a new stick frame goes out at once (< 15 ms)", f is not None and time.time() - t0 < 0.015,
          time.time() - t0)
    # no new frames: repeats at RC_RATE_HZ (100 Hz) until RC_STALE_MS (300 ms), then nothing
    t0 = time.time()
    got = []
    while time.time() - t0 < 0.6:
        f = rig.recv_out(0.05)
        if f:
            got.append(time.time() - t0)
    last = got[-1] if got else 0
    check("repeats the last frame at ~100 Hz while fresh", 20 <= len(got) <= 34, len(got))
    check("stops once the stick frame is older than RC_STALE_MS", 0.2 < last < 0.33, last)


def forward_and_skip(rig):
    rig.drain(rig.fwd)
    for k in range(5):
        rig.send_stick([1500] * 7 + [0], k)
    time.sleep(0.05)
    check("every stick frame is passed on to rc_bridge unchanged", rig.drain(rig.fwd) == 5)


def plan_rules(rig):
    cfg = cfg_with()
    m = RcMapper(cfg)
    good = plan_text(m, cfg)
    for bad in ["P 1 1 255 190 300 100 1000 2000 x1 x2", "X " + good[2:], good + " x5",
                good.replace("100 1000 2000", "0 1000 2000"), good.replace("s1,", "s9,")]:
        rig.send_plan(bad)
    time.sleep(0.05)
    rig.drain(rig.out)
    rig.send_stick([1500, 1700, 1500, 1500, 1000, 1500, 1000, 500])
    f = rig.recv_out(0.2)
    ch = parse_override(f)[3] if f else None
    check("bad plans are refused and the last good plan stays", ch is not None and ch[0] == 1700, ch)
    # rc_bridge "stalls": no plans for 1.5 s, sticks keep flowing
    t0 = time.time()
    n = 0
    while time.time() - t0 < 1.5:
        rig.send_stick([1500, 1550, 1500, 1500, 1000, 1500, 1000, 500])
        time.sleep(0.02)
        n += rig.drain(rig.out)
    check("keeps sending when rc_bridge goes quiet (plan kept)", n > 70, n)


def no_plan(exe):
    rig = Rig(exe)
    try:
        rig.send_stick([1500] * 7 + [0])
        check("sends nothing before the first plan", rig.recv_out(0.2) is None)
        check("but passes stick frames on", rig.drain(rig.fwd) == 1)
        time.sleep(1.1)
        st = dict(l.split("=", 1) for l in open(rig.status).read().split())
        check("status file is written", st.get("plan") == "0" and st.get("rc_in") == "1", st)
    finally:
        rig.close()


def main():
    exe = sys.argv[1]
    no_plan(exe)
    rig = Rig(exe)
    try:
        same_as_python(rig)
        timing(rig)
        forward_and_skip(rig)
        plan_rules(rig)
        time.sleep(1.1)
        st = dict(l.split("=", 1) for l in open(rig.status).read().split())
        check("status shows the plan and the sends", st["plan"] == "1" and int(st["ovr_tx"]) > 500, st)
    finally:
        rig.close()
    print("%d failed" % len(FAILED))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
