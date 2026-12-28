#!/usr/bin/env python
# test-mavlink2.py   (Python 2.7 with a controller's own pymavlink)
#
# rc_bridge.py and stock_menu.py's uplink with MAVLink2 from the vehicle, for both pymavlinks: 1.x of
# Open Solo 4.0.0 and 2.4.37 of 4.1.0. Runs the real bridge on ports, settings and files of its own,
# so nothing is sent to the vehicle or the screen. On a PC, in the unpacked root file system of a
# controller image (WSL, qemu-user-binfmt; scripts/host/test-mavlink2.sh):
#
#   python test-mavlink2.py /path/to/solo-openipc/bin
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

BIN = sys.argv[1]
sys.path.insert(0, BIN)
sys.dont_write_bytecode = True
import rc_bridge as rb

bad = 0


def check(name, ok, more=""):
    global bad
    bad += not ok
    print "%s  %s%s" % ("ok  " if ok else "FAIL", name, "" if ok else "   %r" % (more,))


def v1(msgid, extra, payload, sysid=1, comp=1):
    return rb.MavV1Writer(sysid, comp).frame(msgid, extra, payload)


def v2(msgid, extra, payload, sysid=1, comp=1, trim=True):
    while trim and len(payload) > 1 and payload[-1] == "\0":
        payload = payload[:-1]
    h = struct.pack("<BBBBBB", len(payload), 0, 0, 7, sysid, comp) + struct.pack("<I", msgid)[:3]
    return "\xfd" + h + payload + struct.pack("<H", rb.x25crc(h + payload + chr(extra)))


def heartbeat(armed, mode=5):
    return struct.pack("<IBBBBB", mode, 2, 3, 81 | (armed and 128), 4, 3)


GPS = struct.pack("<QiiiHHHHBB", 0, 470000000, 80000000, 42000, 80, 90, 0, 0, 3, 14)
SYS = struct.pack("<IIIHHhHHHHHHb", 0, 0, 0, 0, 15800, 120, 0, 0, 0, 0, 0, 0, 77)
GIMBAL = "\1" * 30                                        # id 285: MAVLink1 can't carry it

# ------------------------------------------------------------------ the table
lines = []
rb.log = lines.append
table = rb.build_v1_table()
check("table from this pymavlink, nothing logged", len(table) > 150 and not lines, (len(table), lines))
for mid, want in sorted(rb.OWN_MSGS.items()):
    check("table: message %d" % mid, table.get(mid) == want, table.get(mid))
from pymavlink.dialects.v10 import ardupilotmega as dialect
old = hasattr(dialect.mavlink_map[0], "format")
print "      pymavlink %s, %d messages" % ("1.x" if old else "2.x", len(table))
check("table: every length fits MAVLink1", all(0 < n <= 255 for x, n in table.values()))

# ------------------------------------------------------------------ frames
hb2, gps2 = v2(0, 50, heartbeat(True)), v2(24, 24, GPS)
s = rb.MavStream(table, False)
w = v1(0, 50, heartbeat(True))
check("4.0.0 screen: v2 becomes v1", s.feed(hb2 + gps2) == [s.v2_to_v1(f, len(f) - 12) for f in (hb2, gps2)] and
      s.v2_to_v1(hb2, len(hb2) - 12)[3:15] == w[3:15])
m = dialect.MAVLink(None)
back = m.parse_buffer(s.v2_to_v1(gps2, len(gps2) - 12))[0]
check("4.0.0 screen: values survive", (back.lat, back.lon, back.satellites_visible, back.fix_type) == (470000000, 80000000, 14, 3), back)
check("4.0.0 screen: a v2-only message is dropped", s.feed(v2(285, 137, GIMBAL)) == [] and s.v2_dropped == 1)
bad_crc = hb2[:-1] + chr(ord(hb2[-1]) ^ 1)
check("4.0.0 screen: a damaged frame is dropped", s.feed(bad_crc) == [])
s = rb.MavStream(table, True)
data = v1(1, 124, SYS) + hb2 + v2(285, 137, GIMBAL) + bad_crc
check("4.1.0 screen: everything as it came, split anywhere", "".join("".join(s.feed(c)) for c in data) == data)
pairs, on = rb.MavStream(table, True).feed_both(data)
check("4.1.0: sent on unchanged", "".join(on) == data)
check("4.1.0: read as v1", [(ord(a[3]), ord(a[5])) for a, b in pairs] == [(1, 1), (1, 0)] and pairs[1][1] == hb2, pairs)
check("no pymavlink: the armed state is still read", rb.MavStream(dict(rb.OWN_MSGS), True).feed_both(hb2)[0][0][0][12] == chr(209))

# ------------------------------------------------------------------ the real bridge
T = tempfile.mkdtemp()
P = {"RC_IN_PORT": 25005, "BUTTON_PORT": 25016, "MAV_UPLINK_PORT": 24560, "MAV_DOWNLINK_PORT": 24600, "SCREEN_PORT": 25015,
     "OSD_PORT": 24650, "OSD_EXTRAS_PORT": 24591, "INPUT_PORT": 25021, "MENU_PORT": 24670, "MENU_CTL_PORT": 24671,
     "MENU_MAV_PORT": 24672, "RC_SENDER": "python", "IDLE_SCREEN": 0, "TLOG_DIR": T + "/tlog", "LOG_DIR": T}
open(T + "/conf", "w").write("".join("%s=%s\n" % kv for kv in P.items()))


def port(name):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", P[name]))
    s.settimeout(0.2)
    return s


def got(s):
    out = []
    while True:
        try:
            out.append(s.recvfrom(4096))
        except socket.timeout:
            return out


def status():
    try:
        return dict(l.strip().split("=", 1) for l in open(T + "/status"))
    except IOError:
        return {}


def wait_status(key, value, secs=20, each=None):
    end = time.time() + secs
    while time.time() < end:
        if each:
            each()
        if status().get(key) == value:
            return True
        time.sleep(0.3)
    return False


for name, new_screen in (("4.0.0 screen", False), ("4.1.0 screen", True)):
    screen, up = port("SCREEN_PORT"), port("MAV_UPLINK_PORT")
    try:
        os.remove(T + "/status")
    except OSError:
        pass
    code = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, %r); import rc_bridge as rb; rb.CONF = %r; rb.STATUS_FILE = %r; "
            "rb.RCTX_RUN = '/nonexistent'; rb.stm_mavlink2 = lambda path='': %r; sys.modules['last_pos'] = None; rb.main()"
            % (BIN, T + "/conf", T + "/status", new_screen))
    log = open(T + "/bridge.log", "w")
    p = subprocess.Popen([sys.executable, "-c", code], stdout=log, stderr=log)
    down = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    send = lambda armed: down.sendto(v2(0, 50, heartbeat(armed)) + v2(1, 124, SYS) + v2(24, 24, GPS), ("127.0.0.1", P["MAV_DOWNLINK_PORT"]))
    check("%s: bridge starts" % name, wait_status("veh_armed", "0", 40), open(T + "/bridge.log").read()[-600:])
    check("%s: ARMED seen in a v2 heartbeat" % name, wait_status("veh_armed", "1", each=lambda: send(True)), status())
    check("%s: disarmed again" % name, wait_status("veh_armed", "0", each=lambda: send(False)), status())
    got(screen)
    send(True)
    pkts = got(screen)
    body = "".join(d[56:] for d, a in pkts)
    want = [v2(0, 50, heartbeat(True)), v2(1, 124, SYS), v2(24, 24, GPS)]
    if not new_screen:
        want = [rb.MavStream(table, False).feed(f)[0] for f in want]
    check("%s: gets the telemetry as %s" % (name, "v2" if new_screen else "v1"), body == "".join(want), (len(body), len("".join(want))))
    # the STM32's own frames (v2 from the 4.1.0 firmware): Fly held while armed and flying = land,
    # its force disarm goes to the autopilot, anything else unchanged
    if pkts:
        got(up)
        cl = lambda cmd, comp: struct.pack("<7fHBBB", 3.0, 0, 0, 0, 0, 0, 0, cmd, 1, comp, 0)
        mk = v2 if new_screen else v1
        send(True)
        screen.sendto(mk(76, 152, cl(400, 250), 255, 190) + mk(76, 152, cl(42002, 250), 255, 190) + mk(66, 148, "\4\0\1\1\0\1", 255, 190), pkts[0][1])
        time.sleep(1.0)
        ups = "".join(d for d, a in got(up))
        seen = [(rb.command_long_info(a), ord(a[5])) for a, b in rb.MavStream(table, True).feed_both(ups)[0]]
        check("%s: STM32 disarm goes to the autopilot" % name, any(c and c[0] == 400 and c[2] == 1 for c, i in seen), seen)
        check("%s: STM32 Fly hold acted on (a mode command)" % name, any(c and c[0] == 176 for c, i in seen) and
              not any(c and c[0] == 42002 for c, i in seen), seen)
        check("%s: other STM32 messages unchanged" % name, mk(66, 148, "\4\0\1\1\0\1", 255, 190) in ups)
    check("%s: bridge still runs" % name, p.poll() is None, open(T + "/bridge.log").read()[-600:])
    logs = open(T + "/bridge.log").read()
    check("%s: nothing about pymavlink in its log" % name, "unavailable" not in logs, logs)
    if p.poll() is None:
        p.terminate()
    p.wait()
    screen.close()
    up.close()
shutil.rmtree(T)
print "%s, %d failed" % ("FAILED" if bad else "PASS", bad)
sys.exit(bad != 0)
