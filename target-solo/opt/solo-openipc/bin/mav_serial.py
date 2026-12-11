#!/usr/bin/env python
# /opt/solo-openipc/bin/mav_serial.py  (Solo drone, stock Python 2.7 only)
#
# Flight controller serial port <-> WFB-NG MAVLink link, and the copter end of
# the stick link.
#
#   Pixhawk TELEM (FC_SERIAL) --whole frames--> 127.0.0.1:MAV_DOWNLINK_IN  (wfb_tx, radio port 16)
#   wfb_rx (radio port 144) --> 127.0.0.1:MAV_UPLINK_OUT --> this process:
#       RC_CHANNELS_OVERRIDE (#70), RC_OUT=pixrc:   -> stock 26-byte RC packet
#                                                     -> 127.0.0.1:PIXRC_PORT (stock pixrc
#                                                        -> Pixhawk RC input, DSM)
#       RC_CHANNELS_OVERRIDE (#70), RC_OUT=mavlink: -> FC_SERIAL
#       everything else (GCS HEARTBEAT, commands):  -> FC_SERIAL
#
# Safety: this process IS the stick link on the copter. It never exits by
# itself; start-air.sh restarts it if it dies, and stop-air.sh refuses to stop
# it while the vehicle is armed. In pixrc mode RC packets are only produced
# when an override arrives, so if the radio link or the controller stops,
# pixrc's own timeout (rcTimeoutUS, 400 ms) starts the stock RC failsafe.
#
# Armed state comes from the autopilot HEARTBEAT (sysid TARGET_SYSID, not a
# GCS) and is written to /var/run/solo-openipc-air.status as veh_armed=0/1.
# The last known state is kept if heartbeats stop.
#
#   mav_serial.py                  run the bridge
#   mav_serial.py --check-armed N  read FC heartbeats for up to N s, print
#                                  armed=0/1/unknown, exit 0 / 1 / 2
#
# Settings: /opt/solo-openipc/etc/air.conf (KEY=VALUE). No pyserial needed.

import errno
import os
import select
import socket
import struct
import sys
import termios
import time

CONF = "/opt/solo-openipc/etc/air.conf"
STATUS_FILE = "/var/run/solo-openipc-air.status"

DEFAULTS = {
    "FC_SERIAL": "/dev/ttymxc1",
    "FC_BAUD": "921600",
    "FC_FLOW": "1",
    "MAV_DOWNLINK_IN": "14550",
    "MAV_UPLINK_OUT": "14551",
    "MAV_LOCAL_FWD": "",
    "DOWNLINK_MTU": "1024",
    "DOWNLINK_FLUSH_MS": "20",
    "TARGET_SYSID": "1",
    "RC_OUT": "pixrc",
    "PIXRC_PORT": "5005",
    "PIXRC_MAP": "3 1 2 4 5 6 7 8",
    "PIXRC_DEFAULT": "1500 1500 1500 1500 1000 1500 1000 1500",
    "PIXRC_OFFSET": "0 0 0 0 0 0 0 -1000",
    "VIDEO_FEC_K": "8",
    "VIDEO_FEC_N": "12",
    "VIDEO_CTL_PORT": "0",
    "FEC_REVERT_S": "3",
    "DATAFLASH_DIR": "/log/dataflash",          # "" = ack the blocks but keep no file (stock: /log/dataflash)
    "DATAFLASH_KEEP": "100",                     # newest files kept
    "DATAFLASH_MIN_FREE_MB": "100",              # stop writing below this
}

BAUDS = {57600: termios.B57600, 115200: termios.B115200, 230400: termios.B230400}
# Python 2.7.3's termios lacks the high rates; these are the Linux (asm-generic) values.
for _n, _v in (("B460800", 0o010004), ("B500000", 0o010005), ("B921600", 0o010007), ("B1500000", 0o010012)):
    BAUDS[int(_n[1:])] = getattr(termios, _n, _v)

MAV_TYPE_GCS = 6
MAV_MODE_FLAG_SAFETY_ARMED = 128
MSG_HEARTBEAT = 0
MSG_RC_OVERRIDE = 70
MSG_COMMAND_LONG = 76
MSG_COMMAND_ACK = 77
MSG_LOG_DATA_BLOCK = 184     # REMOTE_LOG_DATA_BLOCK
MSG_LOG_BLOCK_STATUS = 185   # REMOTE_LOG_BLOCK_STATUS
CRC_EXTRA = {MSG_HEARTBEAT: 50, MSG_RC_OVERRIDE: 124, MSG_COMMAND_LONG: 152,
             MSG_LOG_DATA_BLOCK: 159}

# Dataflash over MAVLink (LOG_BACKEND_TYPE bit 2). In stock mode the Solo's
# dataflash_logger is ArduPilot's log client; in Solo-NG mode nobody was, so the
# autopilot reported "PreArm: Logging failed" and refused to arm. This process
# now takes that role: it starts the stream (REMOTE_LOG_BLOCK_STATUS seqno START),
# acks every REMOTE_LOG_DATA_BLOCK and writes the blocks to DATAFLASH_DIR. The
# blocks stay on the Solo; they never go down the radio link.
LOG_START = 2147483646       # MAV_REMOTE_LOG_DATA_BLOCK_START
LOG_SYSID = 254              # our ids as the log client
LOG_COMPID = 46              # MAV_COMP_ID_LOG

# Switch back to stock, asked by the controller (rc_bridge.py, A + B held):
# COMMAND_LONG MAV_CMD_USER_1 with param1 = 1. Not passed to the Pixhawk.
# Answered with COMMAND_ACK: 0 = accepted (bin/air_ctl.py then runs stop-air.sh),
# 1 = temporarily rejected (armed). This process never stops the link itself.
MAV_CMD_SOLO_NG = 31010
GOSTOCK_FILE = "/var/run/solo-openipc-air.gostock"   # request for air_ctl.py
UPLINK_FILE = "/var/run/solo-openipc-air.uplink"     # mtime = last valid uplink frame
SOLO_COMPID = 191

# Adaptive video FEC, chosen by the controller (rc_bridge.py) from its wfb_rx
# FEC / lost counts: COMMAND_LONG MAV_CMD_USER_2 param1 = k, param2 = n. Not
# passed to the Pixhawk; answered with COMMAND_ACK (0 applied/unchanged,
# 2 refused values). Applied with wfb_tx's control port (-C VIDEO_CTL_PORT,
# wfb-ng tx_cmd.h CMD_SET_FEC), only when the values change, because every
# change starts a new FEC session. With no valid uplink frame for FEC_REVERT_S
# the air.conf values come back (full protection when the link is bad).
MAV_CMD_VIDEO_FEC = 31011
WFB_CMD_SET_FEC = 1
WFB_CMD_GET_FEC = 3

# Solo settings from the controller's HDMI menu (bin/menu.py), over the radio link
# in Solo-NG mode. Not passed to the Pixhawk.
#   MAV_CMD_USER_3 (31012): param1 = setting number (AIR_SETTINGS), param2 = value
#       -> checked with air_ctl.py's whitelist and written to etc/air.conf (backup
#          air.conf.bak-web); applies at the next start-air.sh, as from the phone page.
#       COMMAND_ACK 0 saved, 1 armed (refused), 2 bad value, 3 unknown setting, 4 write failed
#   MAV_CMD_USER_4 (31013): reply NAMED_VALUE_INT "AIR<n>" for every setting, then ACK 0
# Numbers: "" is 0 for INJECT_RATE and -1 for TXPOWER_MBM; VIDEO_FEC is k * 100 + n.
MAV_CMD_AIR_SET = 31012
MAV_CMD_AIR_GET = 31013
AIR_SETTINGS = {1: "VIDEO", 2: "VIDEO_BITRATE", 3: "VIDEO_GOP", 4: "INJECT_RATE",
                5: "TXPOWER_MBM", 6: "VIDEO_FEC", 7: "VIDEO_TX_RCVBUF"}


def air_number(cfg, key):
    """air.conf value -> the number sent to the controller."""
    try:
        if key == "VIDEO_FEC":
            return int(cfg.get("VIDEO_FEC_K", "8")) * 100 + int(cfg.get("VIDEO_FEC_N", "12"))
        v = cfg.get(key, "")
        if v == "":
            return -1 if key == "TXPOWER_MBM" else 0
        return int(v)
    except ValueError:
        return -1


def air_set(num, value):
    """Write one setting to air.conf: COMMAND_ACK result."""
    try:
        import air_ctl
    except ImportError:
        return 4
    key = AIR_SETTINGS.get(num)
    if key is None:
        return 3
    try:
        if key == "VIDEO_FEC":
            k, n = value // 100, value % 100
            changes = {"VIDEO_FEC_K": air_ctl.SETTABLE["VIDEO_FEC_K"](k),
                       "VIDEO_FEC_N": air_ctl.SETTABLE["VIDEO_FEC_N"](n)}
            if k > n:
                return 2
        elif key == "INJECT_RATE" and value == 0 or key == "TXPOWER_MBM" and value < 0:
            changes = {key: ""}
        else:
            changes = {key: air_ctl.SETTABLE[key](value)}
    except air_ctl.Bad:
        return 2
    try:
        cur = load_conf(CONF)
        if all(cur.get(k, "") == v for k, v in changes.items()):
            return 0
        air_ctl.write_conf(changes)
    except (IOError, OSError), e:
        log("air.conf write failed: %s" % e)
        return 4
    log("settings from the controller's menu: %s" % ", ".join("%s=%s" % kv for kv in sorted(changes.items())))
    return 0


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def load_conf(path):
    cfg = dict(DEFAULTS)
    try:
        f = open(path)
    except IOError:
        log("no %s, using defaults" % path)
        return cfg
    for line in f:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if v[:1] in ('"', "'"):
            end = v.find(v[0], 1)
            v = v[1:end] if end > 0 else v[1:]
        else:
            v = v.split("#", 1)[0].strip()
        cfg[k] = v
    f.close()
    return cfg


def open_serial(dev, baud, flow):
    if baud not in BAUDS:
        raise ValueError("unsupported baud %d" % baud)
    fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    a = termios.tcgetattr(fd)
    a[0] = 0                                   # iflag: raw
    a[1] = 0                                   # oflag
    a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
    if flow:
        a[2] |= getattr(termios, "CRTSCTS", 0x80000000)
    a[3] = 0                                   # lflag
    a[4] = a[5] = BAUDS[baud]
    a[6][termios.VMIN] = 0
    a[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, a)
    termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


# ---- MAVLink framing -------------------------------------------------------

def x25(data, crc=0xFFFF):
    for c in data:
        t = ord(c) ^ (crc & 0xFF)
        t = (t ^ (t << 4)) & 0xFF
        crc = ((crc >> 8) ^ (t << 8) ^ (t << 3) ^ (t >> 4)) & 0xFFFF
    return crc


def frame_len(buf, i):
    """Length of the frame starting at buf[i]; 0 if incomplete, -1 if no start byte."""
    m = buf[i]
    if m == "\xfe":
        if len(buf) - i < 2:
            return 0
        return 8 + ord(buf[i + 1])
    if m == "\xfd":
        if len(buf) - i < 3:
            return 0
        n = 12 + ord(buf[i + 1])
        if ord(buf[i + 2]) & 1:                # signed
            n += 13
        return n
    return -1


def split_frames(buf):
    """(frames, rest, junk_bytes)"""
    out = []
    i = junk = 0
    while i < len(buf):
        n = frame_len(buf, i)
        if n < 0:
            i += 1
            junk += 1
            continue
        if n == 0 or i + n > len(buf):
            break
        out.append(buf[i:i + n])
        i += n
    return out, buf[i:], junk


def decode(fr):
    """(msgid, sysid, payload, crc_ok) of one frame."""
    if fr[0] == "\xfe":
        plen = ord(fr[1])
        sysid = ord(fr[3])
        msgid = ord(fr[5])
        payload = fr[6:6 + plen]
        body = fr[1:6 + plen]
        crc_at = 6 + plen
    else:
        plen = ord(fr[1])
        sysid = ord(fr[5])
        msgid = ord(fr[7]) | (ord(fr[8]) << 8) | (ord(fr[9]) << 16)
        payload = fr[10:10 + plen]
        body = fr[1:10 + plen]
        crc_at = 10 + plen
    ok = None
    if msgid in CRC_EXTRA:
        crc = x25(chr(CRC_EXTRA[msgid]), x25(body))
        ok = struct.unpack("<H", fr[crc_at:crc_at + 2])[0] == crc
    return msgid, sysid, payload, ok


class Armed(object):
    def __init__(self, target):
        self.target = target
        self.state = None
        self.last = 0.0

    def update(self, sysid, payload):
        p = payload + "\0" * 9                 # v2 trims trailing zeros
        mtype, base = ord(p[4]), ord(p[6])
        if sysid != self.target or mtype == MAV_TYPE_GCS:
            return
        self.last = time.time()
        armed = 1 if base & MAV_MODE_FLAG_SAFETY_ARMED else 0
        if armed != self.state:
            self.state = armed
            log("vehicle %s" % ("ARMED" if armed else "disarmed"))
            self.write()

    def write(self):
        tmp = STATUS_FILE + ".tmp"
        f = open(tmp, "w")
        f.write("veh_armed=%d\nveh_hb=%d\n" % (self.state or 0, int(self.last)))
        f.close()
        os.rename(tmp, STATUS_FILE)


class PixRC(object):
    """RC_CHANNELS_OVERRIDE -> stock 26-byte RC packet <u64 ts_us><u16 seq><8 x u16> for pixrc."""

    def __init__(self, cfg):
        self.addr = ("127.0.0.1", int(cfg["PIXRC_PORT"]))
        self.map = [int(x) for x in cfg["PIXRC_MAP"].split()]
        self.last = [int(x) for x in cfg["PIXRC_DEFAULT"].split()]
        self.off = [int(x) for x in cfg["PIXRC_OFFSET"].split()]
        assert len(self.map) == len(self.last) == len(self.off) == 8
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.seq = 0
        self.sent = 0

    def override(self, payload):
        p = payload + "\0" * (18 - len(payload))
        ch = struct.unpack_from("<8H", p, 0)
        out = []
        for slot in range(8):
            v = ch[self.map[slot] - 1]
            if v in (0, 65535):                # release / ignore: hold the last value
                v = self.last[slot]
            else:
                self.last[slot] = v
            out.append(max(0, min(2200, v + self.off[slot])))
        self.seq = (self.seq + 1) & 0xFFFF
        pkt = struct.pack("<QH8H", int(time.time() * 1e6), self.seq, *out)
        self.sock.sendto(pkt, self.addr)
        self.sent += 1
        return out


class DataflashClient(object):
    """The autopilot's MAVLink log client (see LOG_START)."""

    RESTART_S = 3.0      # no block for this long: ask for the stream again (autopilot gives up at 10 s)

    def __init__(self, cfg, target):
        self.target = target
        self.dir = cfg["DATAFLASH_DIR"]
        self.keep = int(cfg["DATAFLASH_KEEP"])
        self.min_free = int(cfg["DATAFLASH_MIN_FREE_MB"]) * 1024 * 1024
        self.seq = 0
        self.last_block = 0.0
        self.last_start = 0.0
        self.f = None
        self.path = None
        self.blocks = 0
        self.max_seq = -1
        self.writing = True

    def frame(self, seqno, status):
        hdr = struct.pack("<BBBBB", 7, self.seq, LOG_SYSID, LOG_COMPID, MSG_LOG_BLOCK_STATUS)
        self.seq = (self.seq + 1) & 0xFF
        body = hdr + struct.pack("<IBBB", seqno, self.target, 1, status)
        return "\xfe" + body + struct.pack("<H", x25(chr(186), x25(body)))

    def tick(self, now):
        """Bytes to send to the autopilot: a START while no blocks arrive."""
        if now - self.last_block > self.RESTART_S and now - self.last_start > 1.0:
            self.last_start = now
            if self.f is not None:
                self.close("stream stopped")
            return self.frame(LOG_START, 1)
        return ""

    def block(self, payload, now):
        """One REMOTE_LOG_DATA_BLOCK payload: the ack to send back."""
        p = payload + "\0" * (206 - len(payload))
        seqno = struct.unpack_from("<I", p, 0)[0]
        if seqno >= LOG_START - 1:
            return ""
        if self.last_block == 0.0 or now - self.last_block > self.RESTART_S:
            log("dataflash: autopilot is streaming its log")
            self.writing = True
        self.last_block = now
        self.blocks += 1
        if self.writing and self.dir:
            self.write(seqno, p[6:206])
        return self.frame(seqno, 1)

    def write(self, seqno, data):
        try:
            if self.f is None:
                self.open()
            if seqno * 200 > 2 ** 31 or self.blocks % 500 == 0 and self.low_space():
                self.close("disk nearly full, not writing")
                self.writing = False
                return
            self.f.seek(seqno * 200)
            self.f.write(data)
            self.max_seq = max(self.max_seq, seqno)
        except (IOError, OSError), e:
            log("dataflash: %s, not writing" % e)
            self.writing = False
            self.f = None

    def low_space(self):
        s = os.statvfs(self.dir)
        return s.f_bavail * s.f_frsize < self.min_free

    def _bin_nums(self):
        nums = []
        for n in os.listdir(self.dir):
            if n.endswith(".BIN") and n[:-4].isdigit():
                nums.append(int(n[:-4]))
        return sorted(nums)

    def open(self):
        if not os.path.isdir(self.dir):
            os.makedirs(self.dir)
        old = self._bin_nums()
        for num in old[:max(0, len(old) - self.keep + 1)]:
            os.remove(os.path.join(self.dir, "%d.BIN" % num))
        if self.low_space():
            raise IOError("less than %d MB free in %s" % (self.min_free >> 20, self.dir))
        last = old[-1] if old else 0
        last_txt = os.path.join(self.dir, "LASTLOG.TXT")
        try:
            last = max(last, int(open(last_txt).read().strip()))
        except (IOError, ValueError):
            pass
        num = last + 1
        f = open(last_txt, "w")
        f.write("%d\n" % num)
        f.close()
        self.path = os.path.join(self.dir, "%d.BIN" % num)
        self.f = open(self.path, "wb")
        self.max_seq = -1
        log("dataflash: writing %s" % self.path)

    def close(self, why):
        try:
            self.f.close()
        except (IOError, OSError):
            pass
        log("dataflash: %s closed (%s, %d KB)" % (self.path, why, (self.max_seq + 1) * 200 / 1024))
        self.f = None


def serial_open_retry(cfg):
    while True:
        try:
            return open_serial(cfg["FC_SERIAL"], int(cfg["FC_BAUD"]), cfg["FC_FLOW"] == "1")
        except OSError as e:
            log("open %s: %s, retrying" % (cfg["FC_SERIAL"], e))
            time.sleep(1)


def check_armed(cfg, secs):
    armed = Armed(int(cfg["TARGET_SYSID"]))
    ser = open_serial(cfg["FC_SERIAL"], int(cfg["FC_BAUD"]), cfg["FC_FLOW"] == "1")
    rx = ""
    end = time.time() + secs
    while time.time() < end and armed.state is None:
        r, _, _ = select.select([ser], [], [], 0.2)
        if not r:
            continue
        try:
            rx += os.read(ser, 4096)
        except OSError as e:
            if e.errno != errno.EAGAIN:
                raise
        frames, rx, _ = split_frames(rx)
        for fr in frames:
            msgid, sysid, payload, ok = decode(fr)
            if msgid == MSG_HEARTBEAT and ok:
                armed.update(sysid, payload)
    os.close(ser)
    if armed.state is None:
        print "armed=unknown"
        return 2
    print "armed=%d" % armed.state
    return armed.state


def main():
    cfg = load_conf(CONF)
    if len(sys.argv) == 3 and sys.argv[1] == "--check-armed":
        sys.exit(check_armed(cfg, float(sys.argv[2])))

    down = ("127.0.0.1", int(cfg["MAV_DOWNLINK_IN"]))
    fwd = []
    for hp in cfg["MAV_LOCAL_FWD"].split():
        h, p = hp.rsplit(":", 1)
        fwd.append((h, int(p)))
    mtu = int(cfg["DOWNLINK_MTU"])
    flush_s = int(cfg["DOWNLINK_FLUSH_MS"]) / 1000.0
    armed = Armed(int(cfg["TARGET_SYSID"]))
    pixrc = PixRC(cfg) if cfg["RC_OUT"] == "pixrc" else None
    dflash = DataflashClient(cfg, armed.target)

    # Keep the last known armed state across restarts of this process.
    try:
        if "veh_armed=1" in open(STATUS_FILE).read():
            armed.state = 1
    except IOError:
        pass

    up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    up.bind(("127.0.0.1", int(cfg["MAV_UPLINK_OUT"])))
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    ser = serial_open_retry(cfg)
    log("serial %s @ %s, downlink -> %s:%d, uplink <- 127.0.0.1:%s, rc_out=%s"
        % (cfg["FC_SERIAL"], cfg["FC_BAUD"], down[0], down[1], cfg["MAV_UPLINK_OUT"], cfg["RC_OUT"]))

    ack_seq = [0]
    up_touch = [0.0]

    def send_ack(command, result):
        hdr = struct.pack("<BBBBB", 3, ack_seq[0], armed.target, SOLO_COMPID, MSG_COMMAND_ACK)
        ack_seq[0] = (ack_seq[0] + 1) & 0xFF
        body = hdr + struct.pack("<HB", command, result)
        fr = "\xfe" + body + struct.pack("<H", x25(chr(143), x25(body)))
        tx.sendto(fr, down)

    # The Solo's CPU temperature for the controller's OSD: NAMED_VALUE_FLOAT
    # (#251) "CPU_TEMP" in deg C every 2 s, from our sysid / compid 191.
    temp_t = [0.0]
    t0 = time.time()

    def send_named_int(name, value, now):
        hdr = struct.pack("<BBBBB", 18, ack_seq[0], armed.target, SOLO_COMPID, 252)
        ack_seq[0] = (ack_seq[0] + 1) & 0xFF
        body = hdr + struct.pack("<Ii10s", int((now - t0) * 1000) & 0xFFFFFFFF, value, name)
        tx.sendto("\xfe" + body + struct.pack("<H", x25(chr(44), x25(body))), down)

    def send_temp(now):
        if now - temp_t[0] < 2.0:
            return
        temp_t[0] = now
        try:
            c = int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000.0
        except (IOError, ValueError):
            return
        hdr = struct.pack("<BBBBB", 18, ack_seq[0], armed.target, SOLO_COMPID, 251)
        ack_seq[0] = (ack_seq[0] + 1) & 0xFF
        body = hdr + struct.pack("<If10s", int((now - t0) * 1000) & 0xFFFFFFFF, c, "CPU_TEMP")
        tx.sendto("\xfe" + body + struct.pack("<H", x25(chr(170), x25(body))), down)

    def uplink_alive():
        now = time.time()
        if now - up_touch[0] >= 2.0:
            up_touch[0] = now
            try:
                open(UPLINK_FILE, "w").close()
            except IOError:
                pass

    # Adaptive FEC (see MAV_CMD_VIDEO_FEC)
    fec_def = (int(cfg["VIDEO_FEC_K"]), int(cfg["VIDEO_FEC_N"]))
    ctl_port = int(cfg["VIDEO_CTL_PORT"] or 0)
    fec_revert = float(cfg["FEC_REVERT_S"])
    fec = {"want": fec_def, "have": None, "req": 0, "next_get": 0.0, "last_up": time.time()}
    ctl = None
    if ctl_port:
        ctl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ctl.bind(("127.0.0.1", 0))
        ctl.setblocking(0)

    def fec_send(cmd, kn=None):
        fec["req"] = (fec["req"] + 1) & 0xFFFFFFFF
        msg = struct.pack("<IB", fec["req"], cmd)
        if kn:
            msg += struct.pack("<BB", kn[0], kn[1])
        try:
            ctl.sendto(msg, ("127.0.0.1", ctl_port))
        except socket.error as e:
            log("wfb_tx control: %s" % e)

    def fec_valid(k, n):
        return 1 <= k <= 32 and k <= n <= 2 * k and n <= 64

    rx = ""          # serial bytes not yet framed
    pend = ""        # whole frames waiting to go down
    pend_t = 0.0
    st = dict(down=0, up=0, junk=0, rc=0, rc_bad=0, rc_other=0, log=0)
    last_rc = None
    stat_t = time.time()

    def to_serial(data):
        while data:
            try:
                k = os.write(ser, data)
                data = data[k:]
            except OSError as e:
                if e.errno != errno.EAGAIN:
                    raise
                select.select([], [ser], [], 0.05)

    def flush():
        tx.sendto(pend, down)
        for a in fwd:
            tx.sendto(pend, a)
        st["down"] += len(pend)

    while True:
        timeout = 1.0
        if pend:
            timeout = max(0.0, pend_t + flush_s - time.time())
        try:
            r, _, _ = select.select([ser, up] + ([ctl] if ctl else []), [], [], timeout)
        except select.error as e:
            if e.args[0] == errno.EINTR:
                continue
            raise

        if up in r:
            data = up.recv(4096)
            st["up"] += len(data)
            frames, rest, junk = split_frames(data)
            st["junk"] += junk + len(rest)
            ser_out = ""
            for fr in frames:
                msgid, sysid, payload, ok = decode(fr)
                if msgid == MSG_RC_OVERRIDE and pixrc is not None:
                    if not ok:
                        st["rc_bad"] += 1
                        continue
                    tgt = ord((payload + "\0" * 18)[16])
                    if tgt not in (0, armed.target):
                        st["rc_other"] += 1
                        continue
                    last_rc = pixrc.override(payload)
                    st["rc"] += 1
                    uplink_alive()
                    fec["last_up"] = time.time()
                elif msgid == MSG_COMMAND_LONG and ok and \
                        struct.unpack_from("<H", payload + "\0" * 33, 28)[0] == MAV_CMD_SOLO_NG:
                    p1 = struct.unpack_from("<f", payload + "\0" * 33, 0)[0]
                    if armed.state == 1:
                        send_ack(MAV_CMD_SOLO_NG, 1)
                        log("switch to stock refused: armed")
                    elif p1 == 1.0:
                        send_ack(MAV_CMD_SOLO_NG, 0)
                        if not os.path.exists(GOSTOCK_FILE):
                            open(GOSTOCK_FILE, "w").close()
                            log("switch to stock requested by the controller")
                    else:
                        send_ack(MAV_CMD_SOLO_NG, 3)   # unsupported
                elif msgid == MSG_COMMAND_LONG and ok and \
                        struct.unpack_from("<H", payload + "\0" * 33, 28)[0] == MAV_CMD_VIDEO_FEC:
                    p1, p2 = struct.unpack_from("<ff", payload + "\0" * 33, 0)
                    k, n = int(round(p1)), int(round(p2))
                    if ctl is None:
                        send_ack(MAV_CMD_VIDEO_FEC, 3)   # no control port: unsupported
                    elif not fec_valid(k, n):
                        send_ack(MAV_CMD_VIDEO_FEC, 2)
                    else:
                        if (k, n) != fec["want"]:
                            log("video FEC %d/%d asked by the controller" % (k, n))
                        fec["want"] = (k, n)
                        send_ack(MAV_CMD_VIDEO_FEC, 0)
                    uplink_alive()
                    fec["last_up"] = time.time()
                elif msgid == MSG_COMMAND_LONG and ok and \
                        struct.unpack_from("<H", payload + "\0" * 33, 28)[0] in (MAV_CMD_AIR_SET, MAV_CMD_AIR_GET):
                    cmd = struct.unpack_from("<H", payload + "\0" * 33, 28)[0]
                    p1, p2 = struct.unpack_from("<ff", payload + "\0" * 33, 0)
                    if cmd == MAV_CMD_AIR_GET:
                        acfg = load_conf(CONF)
                        for num in sorted(AIR_SETTINGS):
                            send_named_int("AIR%d" % num, air_number(acfg, AIR_SETTINGS[num]), time.time())
                        send_ack(cmd, 0)
                    elif armed.state == 1:
                        send_ack(cmd, 1)
                        log("menu setting refused: armed")
                    else:
                        send_ack(cmd, air_set(int(round(p1)), int(round(p2))))
                    uplink_alive()
                    fec["last_up"] = time.time()
                else:
                    if msgid == MSG_HEARTBEAT and ok:
                        fec["last_up"] = time.time()
                        uplink_alive()
                    if msgid == MSG_RC_OVERRIDE and ok:
                        uplink_alive()
                    ser_out += fr
            if ser_out:
                to_serial(ser_out)

        if ser in r:
            try:
                rx += os.read(ser, 4096)
            except OSError as e:
                if e.errno != errno.EAGAIN:
                    raise
            frames, rx, junk = split_frames(rx)
            st["junk"] += junk
            log_acks = ""
            for fr in frames:
                if (fr[0] == "\xfe" and fr[5] == "\xb8") or \
                   (fr[0] == "\xfd" and fr[7:10] == "\xb8\0\0"):
                    # dataflash block: ack it, keep it on the Solo
                    msgid, sysid, payload, ok = decode(fr)
                    if ok:
                        log_acks += dflash.block(payload, time.time())
                        st["log"] += 1
                    continue
                if (fr[0] == "\xfe" and fr[5] == "\0") or \
                   (fr[0] == "\xfd" and fr[7:10] == "\0\0\0"):
                    msgid, sysid, payload, ok = decode(fr)
                    if ok:
                        armed.update(sysid, payload)
                if len(pend) + len(fr) > mtu:
                    flush()
                    pend = ""
                if not pend:
                    pend_t = time.time()
                pend += fr
            if log_acks:
                to_serial(log_acks)
            if len(rx) > 4096:
                rx = rx[-512:]

        if pend and time.time() - pend_t >= flush_s:
            flush()
            pend = ""

        if ctl is not None and ctl in r:
            # wfb_tx answers: req_id u32, rc u32 (network order) [, k u8, n u8 for GET]
            try:
                while True:
                    d = ctl.recv(64)
                    if len(d) >= 8:
                        rc = struct.unpack(">I", d[4:8])[0]
                        if rc:
                            log("wfb_tx control: error %d" % rc)
                            fec["have"] = None
                        elif len(d) >= 10:
                            fec["have"] = (ord(d[8]), ord(d[9]))
            except socket.error:
                pass

        now = time.time()
        if ctl is not None:
            # Link quiet (no RC / heartbeat / command from the controller): full protection.
            if now - fec["last_up"] > fec_revert and fec["want"] != fec_def:
                log("video FEC back to %d/%d (uplink quiet %.1f s)" % (fec_def + (now - fec["last_up"],)))
                fec["want"] = fec_def
            if fec["have"] is not None and fec["have"] != fec["want"]:
                log("video FEC %d/%d -> %d/%d" % (fec["have"] + fec["want"]))
                fec_send(WFB_CMD_SET_FEC, fec["want"])
                fec["have"] = None          # confirmed by the next GET
                fec["next_get"] = now + 0.3
            elif now >= fec["next_get"]:
                # Ask what wfb_tx uses (it may have been restarted with the air.conf values).
                fec["next_get"] = now + (1.0 if fec["have"] is None else 5.0)
                fec_send(WFB_CMD_GET_FEC)
        send_temp(now)
        if armed.last:               # autopilot heard: keep its log stream going
            start = dflash.tick(now)
            if start:
                to_serial(start)
        if now - stat_t >= 10:
            dt = now - stat_t
            log("down %d B/s, up %d B/s, rc %.1f Hz (bad %d, other %d), junk %d, log %.0f blk/s, armed=%s, "
                "hb %.0fs ago, rc=%s"
                % (st["down"] / dt, st["up"] / dt, st["rc"] / dt, st["rc_bad"], st["rc_other"],
                   st["junk"], st["log"] / dt, armed.state, now - armed.last if armed.last else -1, last_rc))
            for k in st:
                st[k] = 0
            stat_t = now
            if armed.state is not None:
                armed.write()


if __name__ == "__main__":
    main()
