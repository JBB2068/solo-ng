#!/usr/bin/env python
# Bench test for the Solo's bin/mav_serial.py without the radio or the Pixhawk
# (Python 2.7, runs on the Solo in stock mode; touches no stock service).
#
#   python mav_serial_bench.py /path/to/mav_serial.py [seconds] [blocks_per_s]
#
# A pty stands in for the Pixhawk and streams dataflash blocks (REMOTE_LOG_DATA_BLOCK)
# as ArduPilot does once armed; the uplink gets RC overrides at 50 Hz and a
# MAV_CMD_USER_5 ping every 50 ms. Prints the ping round trip through
# mav_serial.py's loop (min / median / p99 / max), which is what the sticks see.
# Logs go to /log/rclat-test (on flash, like the real /log/dataflash), removed after.
import fcntl
import imp
import os
import shutil
import socket
import struct
import sys
import time

src = sys.argv[1]
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 60
bps = float(sys.argv[3]) if len(sys.argv) > 3 else 90
TMP = "/log/rclat-test"
UP, DOWN, PIX = 24551, 24550, 25005

if os.path.isdir(TMP):
    shutil.rmtree(TMP)
os.makedirs(TMP)
master, slave = os.openpty()
fcntl.fcntl(master, fcntl.F_SETFL, fcntl.fcntl(master, fcntl.F_GETFL) | os.O_NONBLOCK)
conf = os.path.join(TMP, "air.conf")
f = open(conf, "w")
f.write("FC_SERIAL=%s\nFC_FLOW=0\nMAV_DOWNLINK_IN=%d\nMAV_UPLINK_OUT=%d\nPIXRC_PORT=%d\n"
        "VIDEO_CTL_PORT=\nDATAFLASH_DIR=%s/df\nMAV_LOCAL_FWD=\n" % (os.ttyname(slave), DOWN, UP, PIX, TMP))
f.close()

down = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
down.bind(("127.0.0.1", DOWN))
down.setblocking(0)
pix = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
pix.bind(("127.0.0.1", PIX))
pix.setblocking(0)

pid = os.fork()
if pid == 0:
    os.close(master)
    out = os.open(os.path.join(TMP, "mav_serial.log"), os.O_WRONLY | os.O_CREAT, 0644)
    os.dup2(out, 1)
    os.dup2(out, 2)
    m = imp.load_source("mav_serial_under_test", src)
    m.CONF = conf
    m.STATUS_FILE = os.path.join(TMP, "status")
    if hasattr(m, "UPLINK_FILE"):
        m.UPLINK_FILE = os.path.join(TMP, "uplink")
    m.main()
    os._exit(0)

m = imp.load_source("mav_serial_ref", src)
x25 = m.x25


def v1(msgid, extra, payload, seq=[0]):
    hdr = struct.pack("<BBBBB", len(payload), seq[0] & 0xFF, 255, 190, msgid)
    seq[0] += 1
    body = hdr + payload
    return "\xfe" + body + struct.pack("<H", x25(chr(extra), x25(body)))


time.sleep(2)
up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
t0 = time.time()
next_blk = next_rc = next_ping = t0
blk = 0
tok = 0
sent = {}
rtts = []
rc_in = 0
while time.time() - t0 < secs:
    now = time.time()
    if now >= next_blk:
        next_blk += 1.0 / bps
        # REMOTE_LOG_DATA_BLOCK (#184, extra 159): seqno u32, target sys, target comp, data[200]
        try:
            os.write(master, v1(184, 159, struct.pack("<IBB", blk, 1, 1) + os.urandom(200)))
            blk += 1
        except OSError:
            pass                       # pty full: mav_serial is not reading (counted as not sent)
    if now >= next_rc:
        next_rc += 0.02
        up.sendto(v1(70, 124, struct.pack("<8HBB", *([1500] * 8 + [1, 1]))), ("127.0.0.1", UP))
    if now >= next_ping:
        next_ping += 0.05
        tok = (tok + 1) & 0xFFFF
        sent[tok] = now
        up.sendto(v1(76, 152, struct.pack("<7fHBBB", tok, 0, 0, 0, 0, 0, 0, 31014, 1, 191, 0)),
                  ("127.0.0.1", UP))
    try:
        while True:
            d = down.recv(4096)
            i = d.find("\xfe")
            while i >= 0 and i + 8 <= len(d):
                n = ord(d[i + 1]) + 8
                fr = d[i:i + n]
                if ord(fr[5]) == 252 and fr[14:18] == "PING":
                    t = struct.unpack("<i", fr[10:14])[0]
                    if t in sent:
                        rtts.append(time.time() - sent.pop(t))
                i = d.find("\xfe", i + n)
    except socket.error:
        pass
    try:
        while True:
            pix.recv(64)
            rc_in += 1
    except socket.error:
        pass
    try:
        os.read(master, 4096)          # acks from mav_serial (keep the pty drained)
    except OSError:
        pass
    time.sleep(0.002)

os.kill(pid, 15)
os.waitpid(pid, 0)
rtts.sort()
n = len(rtts)
if n:
    print "pings %d answered of %d; round trip ms: min %.1f median %.1f p99 %.1f max %.1f" % (
        n, tok, rtts[0] * 1e3, rtts[n // 2] * 1e3, rtts[int(n * 0.99)] * 1e3, rtts[-1] * 1e3)
print "rc to pixrc: %.1f Hz; log blocks sent %d (%.0f/s)" % (rc_in / secs, blk, blk / secs)
print "".join(open(os.path.join(TMP, "mav_serial.log")).readlines()[-3:])
shutil.rmtree(TMP)
