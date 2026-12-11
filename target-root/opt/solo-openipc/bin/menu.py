#!/usr/bin/env python
# /opt/solo-openipc/bin/menu.py  (stock Python 2.7 only on the controller)
#
# On-screen settings menu over the HDMI video, worked with the right stick and the
# A / B buttons. See docs/hdmi-menu.md.
#
#   Preset 1 long hold  open / close (rc_bridge.py decides; only while DISARMED)
#   right stick up/down move between rows
#   right stick l/r     change the value on the row (or open the row's page)
#   A                   open a page / run an action / next value
#   B                   back (on the first page: close)
#
# Who does what:
#   rc_bridge.py  owns the safety side: opens the menu only while disarmed, holds roll
#                 and pitch at 1500 in the RC override while it is open (the override
#                 keeps running), closes it on arming, left-stick or flight-button use,
#                 settings mode or idle. Sends us "open", "close why", "stick r p t y",
#                 "btn id event" on 127.0.0.1:MENU_PORT; we answer "alive" (1 s) and
#                 "close" / "switch" on MENU_CTL_PORT.
#   hdmi_osd      draws what we send as "MENU" text on its extras port (OSD_EXTRAS_PORT).
#   web/settings_server.py   its whitelist (validate) and write_conf do every write
#                 to etc/openipc.conf, the same as the phone page.
#   the Solo      bin/mav_serial.py takes Solo settings over the radio link:
#                 COMMAND_LONG MAV_CMD_USER_3 (31012) param1 = setting, param2 = value,
#                 MAV_CMD_USER_4 (31013) = report them all as NAMED_VALUE_INT "AIRn".
#                 They are written to the Solo's etc/air.conf and apply at its next
#                 Solo-NG start, like the phone page's Solo section.
#
#   menu.py               run (start-rc.sh starts it with the bridge when MENU=1)
#   menu.py --dump PAGE   print the MENU text of a page (tests, previews)
#
# The menu code also runs under Python 3 (scripts/host/hdmi-menu-preview.py).

import os
import select
import socket
import struct
import subprocess
import sys
import time

BASE = "/opt/solo-openipc"
CONF = BASE + "/etc/openipc.conf"
sys.path.insert(0, os.path.join(BASE, "web"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web"))
try:
    import settings_server as ss
except (ImportError, SyntaxError):
    ss = None      # Python 3 previews pass their own (scripts/host/hdmi-menu-preview.py)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import camera as cam      # OpenIPC camera settings over the IP tunnel (bin/camera.py)

CAMERA_FLAG = "/var/run/solo-openipc-camera"
RC_STATUS = "/var/run/solo-openipc-rc.status"

DEFAULTS = {"MENU_PORT": "14670", "MENU_CTL_PORT": "14671", "MENU_MAV_PORT": "14672",
            "OSD_EXTRAS_PORT": "14591", "MAV_UPLINK_PORT": "14560", "GCS_SYSID": "255",
            "GCS_COMPID": "190", "TARGET_SYSID": "1", "MENU_INVERT_Y": "0",
            "LOG_DIR": "/log/solo-openipc"}

VISIBLE = 9               # rows on screen (hdmi_osd draws up to 11)
STICK_ON = 330            # us from centre: a stick "press"
STICK_OFF = 180           # back below this: released
REPEAT_FIRST = 0.45       # s held before auto-repeat
REPEAT_EVERY = 0.16
BTN_A, BTN_B = 4, 5
BTN_PAUSE = 3           # Save to vehicle on the parameter pages
EV_CLICK_RELEASE = 2

# The Solo's settings over the radio link (bin/mav_serial.py on the Solo)
MAV_CMD_AIR_SET = 31012   # MAV_CMD_USER_3: param1 setting number, param2 value
MAV_CMD_AIR_GET = 31013   # MAV_CMD_USER_4: report all as NAMED_VALUE_INT "AIR<n>"
SOLO_COMPID = 191
AIR_KEYS = {1: "VIDEO", 2: "VIDEO_BITRATE", 3: "VIDEO_GOP", 4: "INJECT_RATE",
            5: "TXPOWER_MBM", 6: "VIDEO_FEC", 7: "VIDEO_TX_RCVBUF"}
AIR_NUM = dict((v, k) for k, v in AIR_KEYS.items())
ACK_WAIT = 1.0            # s per try
ACK_TRIES = 3


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def text(d):
    return d if isinstance(d, str) else d.decode("ascii", "replace")


def raw(s):
    return s if isinstance(s, bytes) else s.encode("utf-8", "replace")


# ------------------------------------------------------------------ MAVLink v1 (just what we need)

def x25(data, crc=0xFFFF):
    for b in bytearray(data):
        t = b ^ (crc & 0xFF)
        t = (t ^ (t << 4)) & 0xFF
        crc = ((crc >> 8) ^ (t << 8) ^ (t << 3) ^ (t >> 4)) & 0xFFFF
    return crc


CRC_EXTRA = {0: 50, 22: 220, 77: 143, 110: 84, 251: 170, 252: 44}
MSG_LEN = {0: 9, 22: 25, 77: 3, 110: 254, 251: 18, 252: 18}      # full payload length (v2 trims zeros)


class Mav(object):
    def __init__(self, sysid, compid):
        self.sysid, self.compid, self.seq = sysid, compid, 0

    def command_long(self, tsys, tcomp, cmd, p1=0.0, p2=0.0):
        payload = struct.pack("<7fHBBB", p1, p2, 0, 0, 0, 0, 0, cmd, tsys, tcomp, 0)
        hdr = struct.pack("<BBBBB", len(payload), self.seq, self.sysid, self.compid, 76)
        self.seq = (self.seq + 1) & 0xFF
        crc = x25(bytearray([152]), x25(hdr + payload))
        return b"\xfe" + hdr + payload + struct.pack("<H", crc)

    def frame(self, msgid, extra, payload):
        hdr = struct.pack("<BBBBB", len(payload), self.seq, self.sysid, self.compid, msgid)
        self.seq = (self.seq + 1) & 0xFF
        return b"\xfe" + hdr + payload + struct.pack("<H", x25(bytearray([extra]), x25(hdr + payload)))

    def frame2(self, msgid, extra, payload):
        """MAVLink 2 (no signing; trailing zeros trimmed, as the spec asks)."""
        payload = payload.rstrip(b"\0") or b"\0"
        hdr = struct.pack("<BBBBBB", len(payload), 0, 0, self.seq, self.sysid, self.compid) + \
            struct.pack("<I", msgid)[:3]
        self.seq = (self.seq + 1) & 0xFF
        return b"\xfd" + hdr + payload + struct.pack("<H", x25(bytearray([extra]), x25(hdr + payload)))

    # Parameter messages go to the autopilot as MAVLink 2: the Solo-NG link carries v2
    # end to end (wfb-ng is protocol-blind; rc_bridge.py turns v2 into v1 only for the
    # controller's own screen), and ArduPilot answers in v2 once it hears v2.
    def param_request_read(self, tsys, tcomp, name, index=-1):   # PARAM_REQUEST_READ #20
        return self.frame2(20, 214, struct.pack("<hBB16s", index, tsys, tcomp, raw(name)))

    def param_request_list(self, tsys, tcomp):             # PARAM_REQUEST_LIST #21
        return self.frame2(21, 159, struct.pack("<BB", tsys, tcomp))

    def param_set(self, tsys, tcomp, name, value, ptype):  # PARAM_SET #23
        return self.frame2(23, 168, struct.pack("<fBB16sB", value, tsys, tcomp, raw(name), ptype))


def mav_frames(data):
    """(msgid, sysid, compid, payload) of the CRC-valid v1 / v2 frames we know.
    v2 payloads are padded back to their full length."""
    d = bytearray(data)
    i, out = 0, []
    while i + 8 <= len(d):
        if d[i] == 0xFD and i + 12 <= len(d):
            n = d[i + 1]
            end = i + 12 + n + (13 if d[i + 2] & 1 else 0)
            if end > len(d):
                break
            msgid = d[i + 7] | d[i + 8] << 8 | d[i + 9] << 16
            if msgid in CRC_EXTRA:
                crc = x25(bytearray([CRC_EXTRA[msgid]]), x25(bytes(d[i + 1:i + 10 + n])))
                if crc == d[i + 10 + n] | d[i + 11 + n] << 8:
                    p = bytes(d[i + 10:i + 10 + n])
                    p += b"\0" * max(0, MSG_LEN[msgid] - len(p))
                    out.append((msgid, d[i + 5], d[i + 6], p))
            i = end
            continue
        if d[i] != 0xFE:
            i += 1
            continue
        n = d[i + 1]
        if i + 8 + n > len(d):
            break
        msgid = d[i + 5]
        if msgid in CRC_EXTRA:
            body = bytes(d[i + 1:i + 6 + n])
            crc = x25(bytearray([CRC_EXTRA[msgid]]), x25(body))
            if crc == d[i + 6 + n] | d[i + 7 + n] << 8:
                out.append((msgid, d[i + 3], d[i + 4], bytes(d[i + 6:i + 6 + n])))
        i += 8 + n
    return out


# ------------------------------------------------------------------ menu model

class Choice(object):
    """A setting with a fixed list of values. where: "osd" (written at once),
    "conf" (openipc.conf on Save), "solo" (the Solo on Save), "mode" (a MODE_BUTTONS slot)."""

    def __init__(self, key, label, options, where="conf", note=""):
        self.key, self.label, self.options, self.where, self.note = key, label, options, where, note

    def names(self):
        return [o[0] for o in self.options]

    def show(self, v):
        for val, name in self.options:
            if val == v:
                return name
        return v if v not in (None, "") else "--"


class Action(object):
    def __init__(self, label, fn, value=""):
        self.label, self.fn, self.value = label, fn, value


class Page(object):
    def __init__(self, label, title=None):
        self.label, self.title = label, title or label


class Info(object):
    def __init__(self, label, fn):
        self.label, self.fn = label, fn


class Param(object):
    """An ArduPilot parameter on the vehicle. Numbers change by step within lo..hi
    (or cycle through options); show() turns the value into text. alias = (old name,
    scale): ArduCopter 4.7 renamed some parameters and moved them to SI units; on an
    older vehicle the old name is used with old value = value * scale (the same table
    as SoloWebUtility2's param_mgr.PARAM_ALIASES_PRE_4_7)."""

    def __init__(self, name, label=None, step=1, lo=None, hi=None, show=None, options=None, ro=False,
                 alias=None):
        self.name, self.label = name, label or name
        self.step, self.lo, self.hi, self.fmt, self.options, self.ro = step, lo, hi, show, options, ro
        self.alias = alias

    def show(self, v):
        if v is None:
            return "--"
        if self.options:
            for val, name in self.options:
                if abs(val - v) < 1e-6:
                    return name
        if self.fmt:
            return self.fmt(v)
        return fmt_num(v)

    def stepped(self, v, d):
        if self.options:
            vals = [o[0] for o in self.options]
            i = min(range(len(vals)), key=lambda k: abs(vals[k] - v))
            return vals[(i + d) % len(vals)]
        step = self.step or auto_step(v)
        nv = round((v + d * step) / step) * step
        if self.lo is not None:
            nv = max(self.lo, nv)
        if self.hi is not None:
            nv = min(self.hi, nv)
        return nv


def fmt_num(v):
    if abs(v - round(v)) < 1e-6:
        return "%d" % round(v)
    return ("%.3f" % v).rstrip("0").rstrip(".")


def auto_step(v):
    """Step for a parameter we know nothing about: about 1/10 of its size, 1-2-5."""
    a = abs(v)
    if a < 1e-9:
        return 0.1
    e = 10 ** int(("%e" % a).split("e")[1])
    for m in (0.1, 0.2, 0.5, 1):
        if e * m * 10 >= a * 0.999:
            return e * m
    return e


ACT_FS = [(0, "Off"), (1, "RTL"), (2, "Continue mission"), (3, "SmartRTL or RTL"),
          (4, "SmartRTL or Land"), (5, "Land")]
ACT_BATT = [(0, "None"), (1, "Land"), (2, "RTL"), (3, "SmartRTL or RTL"), (4, "SmartRTL or Land"),
            (5, "Terminate")]
OFF_ON = [(0, "Off"), (1, "On")]


def cm_m(v):
    return "%.1f m" % (v / 100.0) if v % 100 else "%d m" % (v // 100)


def cms(v):
    return "%.2f m/s" % (v / 100.0)


def ms(v):
    return "%.1f m/s" % v


# The common ones, with friendly steps; "All parameters" has the rest. Names are
# ArduCopter 4.7's, with the pre-4.7 name as alias where it was renamed.
PARAMS = [
    Param("RTL_ALT_M", "RTL altitude", 1, 0, 300, lambda v: "%d m" % round(v), alias=("RTL_ALT", 100.0)),
    Param("RTL_LOIT_TIME", "RTL hover before land", 1000, 0, 60000, lambda v: "%d s" % (v // 1000)),
    Param("LAND_SPD_MS", "Land speed (final)", 0.05, 0.3, 2, lambda v: "%.2f m/s" % v,
          alias=("LAND_SPEED", 100.0)),
    Param("WP_SPD", "Auto / RTL speed", 0.5, 0.5, 20, ms, alias=("WPNAV_SPEED", 100.0)),
    Param("LOIT_SPEED_MS", "Loiter speed", 0.5, 0.5, 20, ms, alias=("LOIT_SPEED", 100.0)),
    Param("PILOT_SPD_UP", "Climb rate", 0.25, 0.5, 5, ms, alias=("PILOT_SPEED_UP", 100.0)),
    Param("PILOT_SPD_DN", "Descent rate (0 = climb)", 0.25, 0, 5, ms, alias=("PILOT_SPEED_DN", 100.0)),
    Param("ATC_ANGLE_MAX", "Max lean angle", 5, 10, 80, lambda v: "%d\xb0" % round(v),
          alias=("ANGLE_MAX", 100.0)),
    Param("FENCE_ENABLE", "Fence", options=OFF_ON),
    Param("FENCE_ALT_MAX", "Fence altitude", 10, 10, 1000, lambda v: "%d m" % v),
    Param("FENCE_RADIUS", "Fence radius", 25, 30, 10000, lambda v: "%d m" % v),
    Param("FS_GCS_ENABLE", "Link loss action", options=ACT_FS),
    Param("RC_OVERRIDE_TIME", "Stick timeout", 0.5, 0, 10, lambda v: "%.1f s" % v),
    Param("BATT_LOW_VOLT", "Battery low voltage", 0.1, 0, 30, lambda v: "%.1f V" % v),
    Param("BATT_FS_LOW_ACT", "Battery low action", options=ACT_BATT),
    Param("SYSID_MYGCS", "GCS system ID", ro=True),
]


def mbps(v):
    return "%.1f Mbps" % (int(v) / 1e6)


BITRATES = [(str(b), mbps(b)) for b in (800000, 1000000, 1200000, 1500000, 2000000, 2500000,
                                         3000000, 4000000, 5000000, 6000000, 8000000)]
GOPS = [(str(g), "%d frames" % g) for g in (10, 15, 20, 30, 45, 60, 90, 120)]
INJECT = [("", "Driver default")] + [(r, "%s Mbps" % r) for r in ("6", "9", "12", "18", "24", "36", "48", "54")]
TXPOWER = [("", "Driver default")] + [(str(m), "%d dBm" % (m // 100)) for m in (1000, 1300, 1500, 1700, 2000, 2300, 2500, 2800, 3000)]
FECS = [(kn, kn) for kn in ("8/9", "8/10", "8/12", "8/14", "8/16")]
RCVBUF = [(str(b), "%d KB" % (b // 1024)) for b in (262144, 524288, 1048576, 2097152)]
ONOFF = [("1", "On"), ("0", "Off")]
MODE_NAMES = ["STABILIZE", "ACRO", "ALT_HOLD", "AUTO", "GUIDED", "LOITER", "RTL", "CIRCLE",
              "LAND", "DRIFT", "SPORT", "FLIP", "AUTOTUNE", "POSHOLD", "BRAKE", "THROW",
              "GUIDED_NOGPS", "SMART_RTL", "FLOWHOLD", "FOLLOW", "ZIGZAG", "SYSTEMID", "AUTO_RTL"]
# Fly is fixed (click Loiter, hold arm / take off / land) and landing in place is Fly hold only
# (Jon, 2026-12-08), so neither is offered here; see rc_bridge.py MODE_BUTTONS.
MODE_OPTS = [("", "Nothing")] + [(m, m.replace("_", " ").title().replace("Rtl", "RTL")
                                  .replace("Nogps", "no GPS")) for m in MODE_NAMES if m != "LAND"] + \
            [("slot%d" % i, "Mode slot %d" % i) for i in range(1, 7)]
PLANE_MODE_NAMES = ["MANUAL", "CIRCLE", "STABILIZE", "TRAINING", "ACRO", "FBWA", "FBWB", "CRUISE",
                    "AUTOTUNE", "AUTO", "RTL", "LOITER", "TAKEOFF", "AVOID_ADSB", "GUIDED",
                    "QSTABILIZE", "QHOVER", "QLOITER", "QLAND", "QRTL", "QAUTOTUNE", "QACRO", "THERMAL"]
PLANE_MODE_OPTS = [("", "Nothing")] + [(m, m.replace("_", " ")) for m in PLANE_MODE_NAMES] + \
                  [("slot%d" % i, "Mode slot %d" % i) for n, i in enumerate(range(1, 7))]
MODE_BTN_NAMES = [("a", "A"), ("b", "B"), ("loiter", "Pause"), ("rtl", "Home")]
TRIG_NAMES = [("press", "click"), ("short", "short hold"), ("long", "long hold")]
PROFILE_NAMES = ["Lowest latency", "Low latency", "Balanced", "Long range", "Longest range"]


def build_pages(camera):
    """{page id: (title, [items])}"""
    pages = {}
    main = [Page("video", "Video link"),
            Page("solo", "Solo (air side)"),
            Page("osd", "OSD look"),
            Page("buttons", "Flight mode buttons"),
            Page("plane_buttons", "Plane mode buttons"),
            Page("ctrl", "Controller"),
            Page("params", "ArduPilot parameters"),
            Page("status", "Status"),
            Action("Close", "close")]
    if camera:
        main[1] = Page("camera", "Camera (air side)")
    pages["main"] = ("Solo-NG settings", main)
    pages["video"] = ("Video link", [
        Choice("LINK_PROFILE", "Latency / range",
               [(str(i + 1), n) for i, n in enumerate(PROFILE_NAMES)] + [("", "Custom")], "conf",
               "Solo and controller; next Solo-NG start"),
        Choice("FEC_ADAPT", "Adaptive video FEC", ONOFF, "conf", "next Solo-NG start"),
        Info("Channel", lambda m: m.channel()),
        Info("Bandwidth", lambda m: m.cfg.get("BANDWIDTH", "")),
        Info("Link ID", lambda m: m.cfg.get("LINK_ID", "")),
        Action("Save", "save")])
    pages["solo"] = ("Solo (air side)", [
        Choice("VIDEO", "Video", ONOFF, "solo"),
        Choice("VIDEO_BITRATE", "Video bitrate", BITRATES, "solo"),
        Choice("VIDEO_GOP", "Keyframe interval", GOPS, "solo"),
        Choice("VIDEO_FEC", "Video FEC (start)", FECS, "solo"),
        Choice("INJECT_RATE", "Radio rate", INJECT, "solo"),
        Choice("TXPOWER_MBM", "TX power", TXPOWER, "solo"),
        Choice("VIDEO_TX_RCVBUF", "Video send buffer", RCVBUF, "solo"),
        Info("Solo CPU", lambda m: m.solo_temp()),
        Action("Reload from Solo", "solo_get"),
        Action("Save to Solo", "save")])
    labels = {"video0.size": "Resolution", "video0.fps": "Frame rate", "video0.bitrate": "Video bitrate",
              "video0.gopSize": "Keyframe interval", "video0.rcMode": "Bitrate mode",
              "video0.codec": "Codec", "image.mirror": "Mirror", "image.flip": "Flip",
              "wireless.txpower": "TX power", "broadcast.mcs_index": "Radio rate (MCS)"}
    pages["camera"] = ("Camera (air side)", [Choice(k, labels[k], opts, "cam") for k, w, opts in cam.SETTINGS] + [
        Info("Channel / width", lambda m: "%s / %s MHz" % (m.cam.get("wireless.channel") or "--",
                                                           m.cam.get("wireless.width") or "--")),
        Info("Camera CPU", lambda m: (str(m.cam["temp"]) + " \xc2\xb0C") if m.cam.get("temp") else "--"),
        Action("Reload from camera", "cam_get"),
        Action("Save to camera", "save")])
    pages["osd"] = ("OSD look", [
        Action("Hide OSD", "osd_off", "hold Preset 1 to show"),
        Choice("OSD_UNITS", "Units", [("metric", "Metric"), ("imperial", "Imperial")], "osd"),
        Choice("OSD_DIST_UNIT", "Distance", [("", "From units"), ("m", "m"), ("ft", "ft")], "osd"),
        Choice("OSD_SPEED_UNIT", "Speed", [("", "From units"), ("ms", "m/s"), ("kmh", "km/h"),
                                           ("mph", "mph"), ("kn", "kn")], "osd"),
        Choice("OSD_TEMP_UNIT", "Temperature", [("", "From units"), ("c", "\xb0C"), ("f", "\xb0F")], "osd"),
        Choice("OSD_TEXT_SIZE", "Text size", [("s", "Small"), ("m", "Medium"), ("l", "Large")], "osd"),
        Choice("OSD_BG", "Panels", [("dark", "Dark"), ("grey", "Grey"), ("blue", "Blue"),
                                    ("none", "None (text only)")], "osd"),
        Choice("OSD_OPACITY", "Opacity", [(str(p), "%d %%" % p) for p in range(10, 101, 5)], "osd")])
    rows = []
    for b, bn in MODE_BTN_NAMES:
        for t, tn in TRIG_NAMES:
            rows.append(Choice("%s.%s" % (b, t), "%s %s" % (bn, tn), MODE_OPTS, "mode"))
    rows.append(Action("Save (sticks restart)", "save"))
    pages["buttons"] = ("Flight mode buttons", rows)
    prows = []
    for b, bn in MODE_BTN_NAMES:
        for t, tn in TRIG_NAMES:
            prows.append(Choice("%s.%s" % (b, t), "%s %s" % (bn, tn), PLANE_MODE_OPTS, "plane_mode"))
    prows.append(Action("Save (sticks restart)", "save"))
    pages["plane_buttons"] = ("Plane mode buttons", prows)
    ctrl = [Choice("VEHICLE", "At power-on", [("camera", "OpenIPC 5 GHz"), ("solo_ng", "WFB-NG 2.4 GHz"),
                                               ("solo", "Stock SoloLink"), ("ask", "Ask at bootup")],
                   "conf", "next power-on"),
            Choice("IDLE_SLEEP_MIN", "Screen sleep", [("0", "Never")] + [(str(n), "%d min" % n) for n in (5, 10, 20, 30, 60)],
                   "conf", "sticks restart"),
            Choice("DVR_AUTO_ARM", "Record when armed", ONOFF, "conf", "sticks restart"),
            Action("Save", "save"),
            Action("Use Browser Setup", "settings", "video pauses")]
    if not camera:
        ctrl.append(Action("Switch to Solo (stock)", "switch", "like A + B"))
    pages["ctrl"] = ("Controller", ctrl)
    pages["params"] = ("ArduPilot parameters", list(PARAMS) + [
        Page("params_all", "All parameters"),
        Action("Save to vehicle", "save")])
    pages["status"] = ("Status", [
        Info("Mode", lambda m: "Solo-NG, camera" if m.camera else "Solo-NG, Solo"),
        Info("Video signal", lambda m: m.link_text()),
        Info("Video FEC / lost", lambda m: m.fec_text()),
        Info("Solo CPU", lambda m: m.solo_temp()),
        Info("Controller CPU", lambda m: m.ctrl_temp()),
        Info("Channel / link ID", lambda m: "%s / %s" % (m.channel(), m.cfg.get("LINK_ID", ""))),
        Info("Sticks", lambda m: m.rc_text())])
    return pages


PARAM_TRIES = 3           # PARAM_SET resends (SoloWebUtility2: 3 x 0.6 s)
PARAM_WAIT = 0.6

# MAVFTP (https://mavlink.io/en/services/ftp.html), as SoloWebUtility2's param_mgr.MavFtp:
# ArduPilot (4.1+) serves the whole table as @PARAM/param.pck, far faster than PARAM_VALUEs.
FTP_PATH = b"@PARAM/param.pck"
FTP_RESET, FTP_TERMINATE, FTP_OPEN_RO, FTP_READ = 2, 1, 4, 5
FTP_ACK, FTP_NAK, FTP_NAK_EOF = 128, 129, 6
FTP_HDR = "<HBBBBBBI"           # seq, session, opcode, size, req_opcode, burst_complete, pad, offset
FTP_DATA = 251 - 12             # 239 bytes per ReadFile
PCK_TYPES = {1: (1, "<b", 2), 2: (2, "<h", 4), 3: (4, "<i", 6), 4: (4, "<f", 9)}  # -> MAV_PARAM_TYPE


def decode_param_pck(data):
    """ArduPilot param.pck -> ([(name, value, mav_param_type)], count, total). ValueError if bad."""
    data = bytearray(data)
    if len(data) < 6:
        raise ValueError("param.pck too short")
    magic, num, total = struct.unpack("<HHH", bytes(data[:6]))
    if magic not in (0x671b, 0x671c):
        raise ValueError("bad param.pck magic 0x%04x" % magic)
    pos, end, last, out = 6, len(data), "", []
    while len(out) < num:
        while pos < end and data[pos] == 0:        # padding: a value never crosses a packet
            pos += 1
        if pos + 2 > end:
            break
        b0, b1 = data[pos], data[pos + 1]
        pos += 2
        ptype, flags = b0 & 0x0f, b0 >> 4
        common, nlen = b1 & 0x0f, (b1 >> 4) + 1
        if ptype not in PCK_TYPES:
            raise ValueError("unknown param type %d" % ptype)
        name = last[:common] + bytes(data[pos:pos + nlen]).decode("ascii", "replace")
        pos += nlen
        vlen, fmt, mtype = PCK_TYPES[ptype]
        need = vlen * (2 if flags & 1 else 1)       # flag 1: the default follows the value
        if pos + need > end:
            break
        out.append((str(name), float(struct.unpack(fmt, bytes(data[pos:pos + vlen]))[0]), mtype))
        pos += need
        last = name
    return out, num, total


class FtpFetch(object):
    """Reads @PARAM/param.pck over MAVFTP, tick-driven. tick() -> None while busy, True when
    menu.params is filled, False when MAVFTP isn't there or failed (then use PARAM_VALUEs)."""
    TIMEOUT = 0.7
    TRIES = 6

    def __init__(self, menu, now):
        self.m = menu
        self.seq = 0
        self.session = None
        self.size = None
        self.chunks, self.got = [], 0
        self.result = None
        self.send(FTP_RESET, 0, b"", now)        # clear a session a crashed reader left
        self.req = None
        self.request(FTP_OPEN_RO, 0, FTP_PATH, now)

    def send(self, opcode, offset, data, now, size=None):
        self.seq = (self.seq + 1) & 0xffff
        hdr = struct.pack(FTP_HDR, self.seq, self.session or 0, opcode,
                          len(data) if size is None else size, 0, 0, 0, offset)
        body = (hdr + data).ljust(251, b"\0")
        self.m.out.append(("mav", self.m.mav.frame2(110, 84, struct.pack("<BBB", 0, self.m.tsys, self.m.tcomp) + body)))
        return self.seq

    def request(self, opcode, offset, data, now, size=None):
        tries = self.req[4] + 1 if self.req and self.req[1] == opcode and self.req[2] == offset else 1
        seq = self.send(opcode, offset, data, now, size)
        self.req = [seq, opcode, offset, now + self.TIMEOUT, tries, data, size]

    def on_reply(self, p, now):
        p = bytes(p)[3:]                         # target network / system / component
        if self.req is None or len(p) < 12:
            return
        rseq, sess, op, size, req_op, _b, _p, off = struct.unpack(FTP_HDR, p[:12])
        if req_op != self.req[1] or rseq != (self.req[0] + 1) & 0xffff:
            return                               # stale or someone else's
        data = p[12:12 + size]
        if self.req[1] == FTP_OPEN_RO:
            if op != FTP_ACK:
                log("MAVFTP: open refused (%d)" % (bytearray(data[:1]) or [0])[0])
                self.result = False
                return
            self.session = sess
            self.size = struct.unpack("<I", data[:4])[0] if len(data) >= 4 else None
            log("MAVFTP: %s is %s bytes" % (FTP_PATH, self.size))
            self.m.say("Reading parameters (MAVFTP)...", "", now)
            self.req = None
            self.request(FTP_READ, 0, b"", now, FTP_DATA)
            return
        if op == FTP_NAK:                        # ReadFile
            if (bytearray(data[:1]) or [0])[0] == FTP_NAK_EOF:
                self.finish(now)
            else:
                log("MAVFTP: read refused at %d" % self.got)
                self.result = False
            return
        if off != self.got or not data:
            self.finish(now)
            return
        self.chunks.append(data)
        self.got += len(data)
        if self.size and self.got >= self.size:
            self.finish(now)
            return
        if self.size:
            self.m.say("Reading parameters (MAVFTP) %d%%" % (100 * self.got // self.size), "", now)
        self.req = None
        self.request(FTP_READ, self.got, b"", now, FTP_DATA)

    def finish(self, now):
        self.send(FTP_TERMINATE, 0, b"", now)
        self.req = None
        try:
            params, num, total = decode_param_pck(b"".join(self.chunks))
        except ValueError as e:
            log("MAVFTP: %s" % e)
            self.result = False
            return
        if not params or len(params) < num:
            log("MAVFTP: decoded %d of %d" % (len(params), num))
            self.result = False
            return
        for name, value, mtype in params:
            self.m.params[name] = (value, mtype)
        self.m.param_count = total
        self.m.param_seen_t = now
        self.count = len(params)
        log("MAVFTP: %d parameters (%d bytes)" % (len(params), self.got))
        self.result = True

    def tick(self, now):
        if self.result is not None:
            return self.result
        if self.req and now >= self.req[3]:
            if self.req[4] >= self.TRIES:
                log("MAVFTP: no reply to opcode %d at %d" % (self.req[1], self.req[2]))
                if self.session is not None:
                    self.send(FTP_TERMINATE, 0, b"", now)
                return False
            self.request(self.req[1], self.req[2], self.req[5], now, self.req[6])
        return None


class ParamFetch(object):
    """Whole parameter table, the way SoloWebUtility2 does it, driven by tick():
      0. MAVFTP @PARAM/param.pck (FtpFetch) when the vehicle has it (PARAM_FTP=0: skip);
         otherwise PARAM_VALUEs, as SoloWebUtility2's fetch_via_param_messages:
      1. PARAM_REQUEST_LIST; resent every 4 s until something arrives (give up after 12 s);
         the stream is over when nothing came for 1.5 s (sliding timeout).
      2. The missing indices with PARAM_REQUEST_READ by index, in batches that shrink
         every pass (20, 10, 5, 2, 1), each batch waiting until 0.7 s of quiet. ArduPilot
         drops reads when its queue is full, hence the small paced batches. After 5
         passes only while a pass still made progress, at most 12."""
    BATCHES = (20, 10, 5, 2, 1)

    def __init__(self, menu, now, quick=False):
        self.m = menu
        self.quick = quick        # for the common rows: without MAVFTP read just those by name
        self.t0 = self.last_req = self.last_rx = now
        self.got_idx = set()
        self.expected = 0
        self.phase = "stream"
        self.passes = 0
        self.prev_missing = None
        self.queue = []
        self.ftp = None
        if menu.cfg.get("PARAM_FTP", "1") != "0":
            # MAVFTP first (param.pck, a few seconds); PARAM_VALUEs if the vehicle has no MAVFTP
            self.phase = "ftp"
            self.ftp = FtpFetch(menu, now)
        else:
            self.send_list(now)
        menu.say("Reading all parameters...", "", now)

    def send_list(self, now):
        self.last_req = now
        self.m.out.append(("mav", self.m.mav.param_request_list(self.m.tsys, self.m.tcomp)))

    def got(self, index, name, count, now):
        if count:
            self.expected = count
        if index != 65535 and (not self.expected or index < self.expected):   # 65535: a SET reply
            self.got_idx.add(index)
        self.last_rx = now
        if self.phase == "stream" and self.expected and len(self.got_idx) % 50 == 0:
            self.m.say("Reading parameters %d / %d" % (len(self.got_idx), self.expected), "", now)

    def missing(self):
        return [i for i in range(self.expected) if i not in self.got_idx]

    def tick(self, now):
        """None while busy, else (status text, colour)."""
        if self.phase == "ftp":
            r = self.ftp.tick(now)
            if r is None:
                return None
            if r:
                return ("Read all %d parameters (MAVFTP)" % self.ftp.count, "g")
            if self.quick:
                log("parameters: no MAVFTP, reading the common ones by name")
                self.m.read_names(now)
                return ("Reading from the vehicle...", "")
            log("parameters: no MAVFTP, reading them one by one")
            self.phase, self.ftp = "stream", None
            self.t0 = self.last_rx = now
            self.send_list(now)
            return None
        if self.expected and len(self.got_idx) >= self.expected:
            return ("Read all %d parameters" % self.expected, "g")
        if now - self.t0 > 240:
            return ("Parameters: %d of %d read" % (len(self.got_idx), self.expected), "w")
        if self.phase == "stream":
            if not self.got_idx:
                if now - self.t0 > 12:
                    return ("Vehicle not answering", "b")
                if now - self.last_req > 4:
                    self.send_list(now)
                return None
            if now - self.last_rx < 1.5:
                return None
            self.phase = "fill"
        if now - self.last_rx < 0.7 or now - self.last_req < 0.7:
            return None                         # let this batch's answers land
        if not self.queue:
            miss = self.missing()
            self.passes += 1
            if self.passes > 5 and (self.passes > 12 or len(miss) >= self.prev_missing):
                return ("Parameters: %d of %d read" % (len(self.got_idx), self.expected), "w")
            self.prev_missing = len(miss)
            self.queue = miss
            self.batch = self.BATCHES[min(self.passes - 1, len(self.BATCHES) - 1)]
            log("parameters: pass %d, %d missing, batch %d" % (self.passes, len(miss), self.batch))
        todo, self.queue = self.queue[:self.batch], self.queue[self.batch:]
        for i in todo:
            self.m.out.append(("mav", self.m.mav.param_request_read(self.m.tsys, self.m.tcomp, "", i)))
        self.last_req = now
        self.m.say("Reading parameters %d / %d" % (len(self.got_idx), self.expected), "", now)
        return None


class Menu(object):
    def __init__(self, cfg, camera=False, now=None):
        self.cfg = cfg
        self.camera = camera
        self.pages = build_pages(camera)
        self.is_open = False
        self.page = "main"
        self.stack = []
        self.sel = 0
        self.top = 0
        self.staged = {}          # key -> value not saved yet (this page)
        self.warned = False       # B pressed once with unsaved changes
        self.status = ("", "")
        self.status_t = 0.0
        self.solo = {}            # Solo settings as last reported (AIR_KEYS names)
        self.solo_t = 0.0
        self.solo_cpu = None      # (deg C, time)
        self.jobs = []            # pending Solo writes [(number, value)]
        self.job = None           # (number, value, tries, deadline)
        self.job_done = None      # what to do when the queue is empty
        self.out = []             # ("ctl"|"mav", payload) for the loop to send
        self.mav = Mav(int(cfg.get("GCS_SYSID", "255")), int(cfg.get("GCS_COMPID", "190")))
        self.tsys = int(cfg.get("TARGET_SYSID", "1"))
        self.tcomp = int(cfg.get("TARGET_COMPID", "1"))
        # ArduPilot parameters
        self.params = {}          # name -> (value, MAV_PARAM_TYPE)
        self.param_count = 0      # from PARAM_VALUE, 0 = unknown
        self.param_seen_t = 0.0   # last PARAM_VALUE
        self.fetch = None         # ParamFetch while reading the whole table
        self.pjobs = []           # [(name, value, type)] to set
        self.pjob = None          # [name, value, type, tries, deadline]
        self.psaved = 0
        self.pfailed = []
        self.read_t = 0.0         # curated parameters asked at
        self.dyn = {}             # generated pages: "params_all", "pg:<PREFIX>"
        # OpenIPC camera (bin/camera.py, over SSH in a thread)
        self.cam = {}             # camera settings as last read
        self.cam_job = None       # cam.Job running
        self.cam_kind = ""        # "get" / "set"

    # -- values
    def value(self, it):
        if isinstance(it, Param):
            name, scale = self.pname(it)
            v = self.staged[name] if name in self.staged else self.params.get(name, (None, 0))[0]
            return None if v is None else v / scale
        if it.key in self.staged:
            return self.staged[it.key]
        if it.where == "solo":
            return self.solo.get(it.key)
        if it.where == "cam":
            return self.cam.get(it.key) or None
        if it.where in ("mode", "plane_mode"):
            b, t = it.key.split(".")
            key = "PLANE_MODE_BUTTONS" if it.where == "plane_mode" else "MODE_BUTTONS"
            return self.mode_buttons(key).get(b, {}).get(t, "")
        return self.cfg.get(it.key, "")

    def mode_buttons(self, key="MODE_BUTTONS"):
        if ss is not None:
            return ss.settings_view(self.cfg)[key]
        return {}

    def page_def(self, page):
        if page in self.pages:
            return self.pages[page]
        if page not in self.dyn:
            self.dyn[page] = self.make_param_page(page)
        return self.dyn[page]

    def items(self):
        return self.page_def(self.page)[1]

    def make_param_page(self, page):
        if page == "params_all":
            groups = {}
            for n in self.params:
                g = n.split("_", 1)[0]
                groups[g] = groups.get(g, 0) + 1
            rows = [Page("pg:" + g, "%s (%d)" % (g, c)) for g, c in sorted(groups.items())]
            if not rows:
                rows = [Info("Reading parameters", lambda m: m.param_progress())]
            return ("All parameters", rows)
        prefix = page[3:]
        rows = [Param(n, step=None) for n in sorted(self.params) if n.split("_", 1)[0] == prefix]
        return (prefix + " parameters", rows + [Action("Save to vehicle", "save")])

    def param_progress(self):
        return "%d / %s" % (len(self.params), self.param_count or "?")

    # -- status texts for Info rows
    def channel(self):
        """The channel in use: CAMERA_CHANNEL in camera mode (lib.sh camera_channel)."""
        if self.camera and self.cfg.get("CAMERA_CHANNEL"):
            return self.cfg["CAMERA_CHANNEL"]
        return self.cfg.get("CHANNEL", "")

    def solo_temp(self, now=None):
        now = now or time.time()
        if self.solo_cpu and now - self.solo_cpu[1] < 6:
            return "%.0f \xb0C" % self.solo_cpu[0]
        return "--"

    def ctrl_temp(self):
        try:
            return "%.0f \xb0C" % (int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000.0)
        except (IOError, ValueError):
            return "--"

    def wfb(self):
        if ss is None:
            return {}
        return ss.wfb_stats(os.path.join(self.cfg.get("LOG_DIR", "/log/solo-openipc"), "wfb_rx-video.log"))

    def link_text(self):
        st = self.wfb()
        best = None
        for a in (st.get("ant") or {}).values():
            try:
                r = int(a["rssi_avg"])
            except (KeyError, ValueError):
                continue
            best = r if best is None else max(best, r)
        return "%d dBm" % best if best is not None else "no video link"

    def fec_text(self):
        p = (self.wfb().get("pkt") or {})
        return "%s / %s per s" % (p.get("fec_rec", "-"), p.get("lost", "-")) if p else "--"

    def rc_text(self):
        try:
            d = dict(l.split("=", 1) for l in open(RC_STATUS).read().split() if "=" in l)
        except IOError:
            return "--"
        return "%s Hz in, %s" % (d.get("rc_in", "?"), "ok" if d.get("stale", "0") in ("0", "") else "stale")

    def say(self, msg, colour="", now=None):
        self.status = (msg, colour)
        self.status_t = (now or time.time()) + 6.0
        log("menu: %s" % msg)

    # -- input
    def open(self, now):
        self.is_open = True
        self.page, self.stack, self.sel, self.top = "main", [], 0, 0
        self.staged, self.warned = {}, False
        self.reload()
        self.status = ("", "")
        if not self.camera:
            self.solo_get(now, quiet=True)
        else:
            self.cam_get(now, quiet=True)

    def close(self):
        self.is_open = False
        self.staged = {}
        self.jobs, self.job = [], None

    def reload(self):
        if ss is not None:
            self.cfg = dict(self.cfg, **ss.read_conf())

    def pname(self, it):
        """(name on this vehicle, scale) of a Param: its alias on pre-4.7 ArduCopter."""
        if it.alias and it.name not in self.params and it.alias[0] in self.params:
            return it.alias
        return it.name, 1.0

    def param_step(self, it, cur, d):
        name, scale = self.pname(it)
        ptype = self.params.get(name, (None, 9))[1]
        if it.step is None and not it.options:
            st = auto_step(cur)
            if 1 <= ptype <= 8:               # integer types
                st = max(1, int(round(st)))
            it = Param(it.name, step=st)
        nv = it.stepped(cur, d) * scale
        if 1 <= ptype <= 8:
            nv = int(round(nv))
        return nv

    def move(self, d):
        n = len(self.items())
        self.sel = (self.sel + d) % n
        self.warned = False

    def go(self, page, now=None):
        now = now or time.time()
        self.stack.append((self.page, self.sel, self.top))
        self.page, self.sel, self.top = page, 0, 0
        self.staged, self.warned = {}, False
        self.reload()
        if page == "solo":
            self.solo_get(now, quiet=bool(self.solo))
        elif page == "camera":
            self.cam_get(now)
        elif page == "params":
            # the whole table over MAVFTP when the vehicle has it (a few seconds), else
            # just these rows by name
            if (self.fetch is None and self.cfg.get("PARAM_FTP", "1") != "0"
                    and (not self.param_count or now - self.param_seen_t > 300)):
                self.fetch = ParamFetch(self, now, quick=True)
            elif self.fetch is None:
                self.read_names(now)
        elif page == "params_all":
            self.dyn.pop("params_all", None)
            if self.fetch is None and (not self.param_count or len(self.params) < self.param_count
                                       or now - self.param_seen_t > 300):
                self.fetch = ParamFetch(self, now)
        elif page.startswith("pg:"):
            self.dyn.pop(page, None)

    def read_names(self, now):
        """PARAM_REQUEST_READ for the common rows (both names where 4.7 renamed one)."""
        for p in PARAMS:
            for name in (p.name, p.alias[0]) if p.alias else (p.name,):
                self.out.append(("mav", self.mav.param_request_read(self.tsys, self.tcomp, name)))
        self.say("Reading from the vehicle...", "", now)
        self.read_t = now

    def back(self, now):
        if self.staged and not self.warned:
            self.warned = True
            self.say("Not saved: B again to drop the changes", "w", now)
            return
        self.staged, self.warned = {}, False
        if not self.stack:
            self.out.append(("ctl", "close"))
            return
        self.page, self.sel, self.top = self.stack.pop()
        self.status = ("", "")
        if self.page == "params_all":
            self.dyn.pop("params_all", None)

    def change(self, d, now):
        it = self.items()[self.sel]
        if isinstance(it, (Page, Action)):
            if d > 0:
                self.select(now)
            else:
                self.back(now)
            return
        if isinstance(it, Param):
            cur = self.value(it)
            if it.ro:
                return
            if cur is None:
                self.say("%s: not read from the vehicle" % it.name, "w", now)
                return
            self.staged[self.pname(it)[0]] = self.param_step(it, cur, d)
            self.warned = False
            return
        if not isinstance(it, Choice):
            return
        vals = it.names()
        cur = self.value(it)
        i = vals.index(cur) if cur in vals else (0 if d > 0 else len(vals) - 1) - d
        nv = vals[(i + d) % len(vals)]
        if it.key == "LINK_PROFILE" and nv == "":      # "Custom" is only ever shown, not picked
            nv = vals[(i + 2 * d) % len(vals)]
        if it.where == "osd":
            self.write_conf({it.key: nv}, now, quiet=True)
            self.say("%s: %s" % (it.label, it.show(nv)), "g", now)
            return
        self.staged[it.key] = nv
        self.warned = False
        if it.note:
            self.say("Save to apply (%s)" % it.note, "", now)

    def select(self, now):
        it = self.items()[self.sel]
        if isinstance(it, Page):
            if it.label == "solo" and self.camera:
                return
            self.go(it.label, now)
        elif isinstance(it, Action):
            getattr(self, "act_" + it.fn)(now)
        elif isinstance(it, (Choice, Param)):
            self.change(1, now)

    def can_save(self):
        return any(isinstance(it, Action) and it.fn == "save" for it in self.items())

    def pause_save(self, now):
        """Pause click (Jon, 2026-12-08): the page's Save, on every page that has one."""
        if self.can_save():
            self.act_save(now)
        else:
            self.say("Nothing to save on this page", "", now)

    # -- actions
    def act_close(self, now):
        self.out.append(("ctl", "close"))

    def act_osd_off(self, now):
        try:
            open("/var/run/solo-openipc-osd.disable", "w").close()
        except OSError as e:
            self.say("Hide OSD failed: %s" % e, "e", now)
            return
        self.out.append(("ctl", "close"))

    def act_solo_get(self, now):
        # Reload = start again from the Solo's values: drop this page's unsaved changes
        # (Jon, 2026-12-08: they stayed on screen after a reload)
        self.drop_staged()
        self.solo_get(now)

    def act_cam_get(self, now):
        self.drop_staged()
        self.cam_get(now)

    def drop_staged(self):
        if self.staged:
            log("reload: dropped unsaved %s" % ", ".join(sorted(str(k) for k in self.staged)))
        self.staged = {}
        self.warned = False

    def act_settings(self, now):
        self.say("Browser setup: video pauses", "w", now)
        spawn(["sh", BASE + "/settings-mode.sh", "on"])

    def act_switch(self, now):
        self.say("Switching to Solo...", "w", now)
        self.out.append(("ctl", "switch"))

    def act_save(self, now):
        if not self.staged:
            self.say("Nothing changed", "", now)
            return
        if self.page == "solo":
            self.solo_set(dict(self.staged), now, then=None)
            return
        if self.page == "camera":
            if self.cam_job is not None:
                self.say("Camera busy: try again", "w", now)
                return
            try:
                cam.validate(self.staged, self.cam)
            except cam.Bad as e:
                self.say("Not saved: %s" % e, "b", now)
                return
            self.cam_kind = "set"
            self.cam_job = cam.Job(cam.set_, dict(self.staged), dict(self.cam))
            self.say("Sending to the camera...", "", now)
            return
        if self.page == "params" or self.page.startswith("pg:"):
            # feature switches first: their sub-parameters only exist once enabled
            order = sorted(self.staged, key=lambda n: (0 if n.endswith("_ENABLE") or n.endswith("_TYPE")
                                                        or n == "BATT_MONITOR" else 1, n))
            self.pjobs = [(n, self.staged[n], self.params.get(n, (0, 9))[1]) for n in order]
            self.pjob, self.psaved, self.pfailed = None, 0, []
            self.say("Sending to the vehicle...", "", now)
            self.next_pjob(now)
            return
        if self.page == "video":
            ch = dict(self.staged)
            prof = ch.pop("LINK_PROFILE", None)
            if ch:
                if not self.write_conf(ch, now):
                    return
            if prof:
                if self.camera:
                    self.say("Latency / range: Solo only for now", "w", now)
                    return
                name, ctrl, solo = ss.link_profile(int(prof))
                solo = dict(solo)
                solo["VIDEO_FEC"] = "%s/%s" % (solo.pop("VIDEO_FEC_K"), solo.pop("VIDEO_FEC_N"))
                # The Solo first, as the phone page: FEC_START must match its k/n.
                self.solo_set(solo, now, then=("profile", ctrl, name), profile=True)
                return
            self.staged = {}
            self.say("Saved: next Solo-NG start", "g", now)
            return
        if self.page in ("buttons", "plane_buttons"):
            key = "PLANE_MODE_BUTTONS" if self.page == "plane_buttons" else "MODE_BUTTONS"
            mb = self.mode_buttons(key)
            for k, v in self.staged.items():
                b, t = k.split(".")
                mb.setdefault(b, {})[t] = v
            if self.write_conf({key: mb}, now):
                self.staged = {}
                self.say("Saved: the sticks restart now", "g", now)
                spawn(["sh", BASE + "/settings-mode.sh", "apply"])
            return
        if self.page == "ctrl":
            if self.write_conf(dict(self.staged), now):
                restart = "IDLE_SLEEP_MIN" in self.staged or "DVR_AUTO_ARM" in self.staged
                self.staged = {}
                self.say("Saved" + (": the sticks restart now" if restart else ": next power-on"), "g", now)
                if restart:
                    spawn(["sh", BASE + "/settings-mode.sh", "apply"])

    def write_conf(self, changes, now, quiet=False):
        if ss is None:
            self.cfg.update(changes)
            return True
        try:
            ok = ss.validate(changes)
            ss.write_conf(ok)
        except Exception as e:      # ss.Bad, IOError
            self.say("Not saved: %s" % e, "b", now)
            return False
        log("saved %s" % ", ".join("%s=%s" % kv for kv in sorted(ok.items())))
        self.reload()
        return True

    # -- the OpenIPC camera over the IP tunnel
    def cam_get(self, now, quiet=False):
        if self.cam_job is not None:
            return
        self.cam_kind = "get"
        self.cam_job = cam.Job(cam.get)
        if not quiet:
            self.say("Asking the camera...", "", now)

    def cam_tick(self, now):
        """True when a camera job finished (redraw)."""
        if self.cam_job is None or self.cam_job.is_alive():
            return False
        ok, res = self.cam_job.result or (False, "no answer")
        kind, job, self.cam_job = self.cam_kind, self.cam_job, None
        if kind == "get":
            if ok:
                self.cam = res
                if self.status[0] == "Asking the camera...":
                    self.say("Camera settings loaded", "g", now)
            else:
                log("camera: %s" % res)
                if self.page == "camera":
                    self.say("Camera: %s" % res, "b", now)
            return True
        if ok:
            sent = job.args[0]
            self.cam.update(sent)
            if self.page == "camera":
                for k, v in sent.items():
                    if self.staged.get(k) == v:
                        del self.staged[k]
            self.say(res[:1].upper() + res[1:], "g", now)
            log("camera %s" % res)
        else:
            self.say("Camera: %s" % res, "b", now)
        return True

    # -- the Solo over the radio link
    def solo_get(self, now, quiet=False):
        self.out.append(("mav", self.mav.command_long(self.tsys, SOLO_COMPID, MAV_CMD_AIR_GET, 0.0)))
        if not quiet:
            self.say("Asking the Solo...", "", now)
        self.solo_ask_t = now

    def solo_set(self, changes, now, then=None, profile=False):
        jobs = []
        for k, v in sorted(changes.items()):
            if k == "VIDEO_FEC":
                kk, nn = v.split("/")
                num = int(kk) * 100 + int(nn)
            elif v == "":
                num = 0 if k == "INJECT_RATE" else -1
            else:
                num = int(v)
            jobs.append((AIR_NUM[k], num))
        self.jobs = jobs
        self.job = None
        self.job_done = (then, profile, changes)
        self.say("Sending to the Solo...", "", now)
        self.next_job(now)

    def next_job(self, now):
        if self.job is None and self.jobs:
            n, v = self.jobs.pop(0)
            self.job = [n, v, 0, 0.0]
        if self.job is None:
            then, profile, changes = self.job_done or (None, False, {})
            self.job_done = None
            self.solo.update(changes)
            self.staged = {}
            if then and then[0] == "profile":
                # LINK_PROFILE / FEC_LEVELS / FEC_START from the profile table, written as the
                # phone page does: the whitelist refuses LINK_PROFILE, and before 2026-12-08 that
                # failed quietly, so the controller kept the old step (Jon: "back to Balanced").
                try:
                    self.raw_conf(then[1])
                except Exception as e:
                    self.say("Solo saved, controller not: %s" % e, "b", now)
                    return
                log("saved %s" % ", ".join("%s=%s" % kv for kv in sorted(then[1].items())))
                self.say("%s saved: next Solo-NG start" % then[2], "g", now)
            else:
                if not profile and ss is not None and \
                        any(k in changes for k in ("INJECT_RATE", "VIDEO_BITRATE", "VIDEO_FEC", "VIDEO_TX_RCVBUF")):
                    self.raw_conf({"LINK_PROFILE": ""})    # set by hand: the slider shows "Custom"
                self.say("Saved on the Solo: next Solo-NG start", "g", now)
            self.solo_get(now, quiet=True)
            return
        if self.job[2] >= ACK_TRIES:
            self.say("Solo not answering: nothing more sent", "b", now)
            self.jobs, self.job, self.job_done = [], None, None
            return
        self.job[2] += 1
        self.job[3] = now + ACK_WAIT
        self.out.append(("mav", self.mav.command_long(self.tsys, SOLO_COMPID, MAV_CMD_AIR_SET,
                                                      float(self.job[0]), float(self.job[1]))))

    def next_pjob(self, now):
        if self.pjob is None and self.pjobs:
            n, v, t = self.pjobs.pop(0)
            self.pjob = [n, v, t, 0, 0.0]
        if self.pjob is None:
            if self.pfailed:
                for n in list(self.staged):
                    if n not in self.pfailed:
                        del self.staged[n]
                self.say("Saved %d, failed: %s" % (self.psaved, " ".join(self.pfailed)), "b", now)
            else:
                self.staged = {}
                self.say("Saved %d parameter%s on the vehicle" % (self.psaved, "" if self.psaved == 1 else "s"),
                         "g", now)
            return
        if self.pjob[3] >= PARAM_TRIES:
            log("vehicle didn't confirm %s" % self.pjob[0])
            self.pfailed.append(self.pjob[0])
            self.pjob = None
            self.next_pjob(now)
            return
        self.pjob[3] += 1
        self.pjob[4] = now + PARAM_WAIT
        self.out.append(("mav", self.mav.param_set(self.tsys, self.tcomp, self.pjob[0],
                                                   float(self.pjob[1]), self.pjob[2])))

    def on_param(self, p, now):
        value, count, index = struct.unpack("<fHH", p[:8])
        name = text(p[8:24]).split("\0")[0]
        ptype = bytearray(p[24:25])[0] if len(p) > 24 else 9
        if not name:
            return
        self.params[name] = (value, ptype)
        if count:
            self.param_count = count
        self.param_seen_t = now
        if self.fetch is not None:
            self.fetch.got(index, name, count, now)
        if self.pjob is not None and name == self.pjob[0] and self.pjob[3] > 0:
            # as SoloWebUtility2's commit_param_mavlink: the echo confirms, another value = refused
            want = float(self.pjob[1])
            diff = abs(value - want)
            if diff < 0.01 or diff / max(abs(want), 1.0) < 0.001:
                log("vehicle: %s = %s" % (name, fmt_num(value)))
                self.psaved += 1
            else:
                log("vehicle refused %s = %s (has %s)" % (name, fmt_num(want), fmt_num(value)))
                self.pfailed.append(name)
            self.pjob = None
            self.next_pjob(now)

    def raw_conf(self, changes):
        """Internal values the page's whitelist doesn't take (LINK_PROFILE)."""
        if ss is not None:
            ss.write_conf(changes)
            self.reload()

    def on_mav(self, data, now):
        changed = False
        for msgid, sysid, compid, p in mav_frames(data):
            if msgid == 22 and sysid == self.tsys:      # PARAM_VALUE
                self.on_param(p, now)
                changed = True
                continue
            if msgid == 110 and sysid == self.tsys:     # FILE_TRANSFER_PROTOCOL (MAVFTP)
                if self.fetch is not None and self.fetch.ftp is not None:
                    self.fetch.ftp.on_reply(p, now)
                    changed = True
                continue
            if compid != SOLO_COMPID:
                continue
            if msgid == 252 and len(p) >= 18:           # NAMED_VALUE_INT
                v = struct.unpack("<i", p[4:8])[0]
                name = text(p[8:18]).split("\0")[0]
                if name.startswith("AIR") and name[3:].isdigit() and int(name[3:]) in AIR_KEYS:
                    k = AIR_KEYS[int(name[3:])]
                    if k == "VIDEO_FEC":
                        val = "%d/%d" % (v // 100, v % 100)
                    elif k == "INJECT_RATE":
                        val = str(v) if v > 0 else ""
                    elif k == "TXPOWER_MBM":
                        val = str(v) if v >= 0 else ""
                    else:
                        val = str(v)
                    if self.solo.get(k) != val:
                        changed = True
                    self.solo[k] = val
                    self.solo_t = now
            elif msgid == 251 and len(p) >= 18:         # NAMED_VALUE_FLOAT
                if text(p[8:18]).split("\0")[0] == "CPU_TEMP":
                    self.solo_cpu = (struct.unpack("<f", p[4:8])[0], now)
            elif msgid == 77 and len(p) >= 3:           # COMMAND_ACK
                cmd, res = struct.unpack("<HB", p[:3])
                if cmd == MAV_CMD_AIR_SET and self.job is not None:
                    if res == 0:
                        self.job = None
                        self.next_job(now)
                    else:
                        why = {1: "Solo armed", 2: "value refused", 3: "Solo too old", 4: "write failed"}
                        self.say("Solo: %s" % why.get(res, "refused %d" % res), "b", now)
                        self.jobs, self.job, self.job_done = [], None, None
                    changed = True
                elif cmd == MAV_CMD_AIR_GET:
                    if res == 0 and self.status[0] == "Asking the Solo...":
                        self.say("Solo settings loaded", "g", now)
                    elif res != 0:
                        self.say("Solo can't report (update its mav_serial.py)", "b", now)
                    changed = True
        return changed

    def tick(self, now):
        if self.job is not None and now >= self.job[3]:
            self.next_job(now)
        if self.pjob is not None and now >= self.pjob[4]:
            self.next_pjob(now)
        if self.fetch is not None:
            done = self.fetch.tick(now)
            if done is not None:
                self.fetch = None
                self.dyn.pop("params_all", None)
                self.say(done[0], done[1], now)
        elif self.status[0] == "Reading from the vehicle...":
            if self.param_seen_t > self.read_t and now - self.param_seen_t > 1.0:
                self.say("Read from the vehicle", "g", now)
            elif self.param_seen_t <= self.read_t and now - self.read_t > 3:
                self.say("Vehicle not answering", "b", now)
        if self.status[0] == "Asking the Solo..." and now - getattr(self, "solo_ask_t", now) > 3:
            self.say("Solo not answering (is it in Solo-NG?)", "b", now)

    # -- drawing (text for hdmi_osd, see menu_feed in build/hdmi_osd/hdmi_osd.c)
    def render(self, now=None):
        now = now or time.time()
        if not self.is_open:
            return "MENU\nOFF"
        title, items = self.page_def(self.page)
        n = len(items)
        self.sel = min(self.sel, n - 1)
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + VISIBLE:
            self.top = self.sel - VISIBLE + 1
        crumb = "%d/%d" % (self.sel + 1, n)
        lines = ["MENU", "T\t%s\t%s" % (title, crumb)]
        for i in range(self.top, min(n, self.top + VISIBLE)):
            it = items[i]
            fl = "s" if i == self.sel else ""
            val = ""
            if isinstance(it, Page):
                fl += "a"
                if it.label == "solo" and self.camera:
                    fl += "d"
            elif isinstance(it, Action):
                fl += "a"
                val = it.value
            elif isinstance(it, Info):
                fl += "d" if i != self.sel else ""
                val = it.fn(self)
            elif isinstance(it, Param):
                v = self.value(it)
                fl += "d" if (it.ro or v is None) else "e"
                if self.pname(it)[0] in self.staged:
                    fl += "c"
                val = it.show(v)
            elif isinstance(it, Choice):
                fl += "e"
                v = self.value(it)
                if it.where in ("solo", "cam") and v is None:
                    fl += "d"
                if it.key in self.staged:
                    fl += "c"
                val = it.show(v)
            if i == self.top and self.top > 0:
                fl += "u"
            if i == self.top + VISIBLE - 1 and i < n - 1:
                fl += "v"
            label = it.title if isinstance(it, Page) else it.label
            lines.append("R\t%s\t%s\t%s" % (fl, clean(label), clean(val)))
        msg, col = self.status
        if msg and now < self.status_t:
            lines.append("S\t%s\t%s" % (clean(msg), col))
        elif self.staged:
            lines.append("S\tChanged: Pause to save\tw")
        it = items[self.sel]
        if self.can_save():
            hint = "Stick: move / change   B: back   Pause: save"
        elif isinstance(it, (Choice, Param)):
            hint = "Stick: move / change   A: next value   B: back"
        elif not self.stack:
            hint = "Stick: move   A: open   B or Preset 1: close"
        else:
            hint = "Stick: move   A: select   B: back"
        lines.append("H\t%s" % hint)
        return "\n".join(lines)


def clean(s):
    s = str(s).replace("\t", " ").replace("\n", " ")
    return s.replace("\xb0", "\xc2\xb0") if not isinstance(s, type(u"")) else s


class Stick(object):
    """Right stick -> up / down / left / right steps with auto-repeat."""

    def __init__(self, invert_y=False):
        self.dir = None
        self.t0 = 0.0
        self.next = 0.0
        self.inv = invert_y

    def feed(self, roll, pitch, now):
        dx, dy = roll - 1500, pitch - 1500
        if self.inv:
            dy = -dy
        d = None
        if self.dir is not None:
            ax = dx if self.dir in ("left", "right") else dy
            if abs(ax) > STICK_OFF:
                d = self.dir
        if d is None:
            if abs(dy) >= STICK_ON and abs(dy) >= abs(dx):
                d = "up" if dy < 0 else "down"      # stick forward = lower pitch value
            elif abs(dx) >= STICK_ON:
                d = "right" if dx > 0 else "left"
        if d is None:
            self.dir = None
            return None
        if d != self.dir:
            self.dir, self.t0, self.next = d, now, now + REPEAT_FIRST
            return d
        if now >= self.next:
            self.next = now + REPEAT_EVERY
            return d
        return None


def spawn(args):
    try:
        devnull = open(os.devnull, "w")
        subprocess.Popen(args, stdout=devnull, stderr=devnull, close_fds=True,
                         preexec_fn=os.setsid)
        devnull.close()
    except OSError as e:
        log("%s: %s" % (" ".join(args), e))


def load_conf():
    cfg = dict(DEFAULTS)
    if ss is not None:
        cfg.update(ss.read_conf())
    return cfg


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--dump":
        m = Menu(load_conf(), os.path.exists(CAMERA_FLAG))
        m.is_open = True
        if sys.argv[2] != "main":
            m.go(sys.argv[2])
        sys.stdout.write(m.render() + "\n")
        return
    cfg = load_conf()
    m = Menu(cfg, os.path.exists(CAMERA_FLAG))
    stick = Stick(cfg.get("MENU_INVERT_Y") == "1")
    ev = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ev.bind(("127.0.0.1", int(cfg["MENU_PORT"])))
    mav = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    mav.bind(("127.0.0.1", int(cfg["MENU_MAV_PORT"])))
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    osd = ("127.0.0.1", int(cfg["OSD_EXTRAS_PORT"]))
    ctl = ("127.0.0.1", int(cfg["MENU_CTL_PORT"]))
    uplink = ("127.0.0.1", int(cfg["MAV_UPLINK_PORT"]))
    log("menu up: events udp:%s, solo mavlink udp:%s, drawing -> %s" % (cfg["MENU_PORT"], cfg["MENU_MAV_PORT"], osd))
    next_alive = 0.0
    next_draw = 0.0
    last_ev = 0.0
    dirty = False
    while True:
        now = time.time()
        r = select.select([ev, mav], [], [], max(0.0, min(next_alive, next_draw if m.is_open else next_alive) - now) + 0.01)[0]
        now = time.time()
        if ev in r:
            msg = text(ev.recv(512)).split()
            last_ev = now
            if msg and msg[0] == "open":
                m.camera = os.path.exists(CAMERA_FLAG)
                m.pages = build_pages(m.camera)
                m.open(now)
                log("open")
                dirty = True
            elif msg and msg[0] == "close":
                log("closed by the bridge: %s" % " ".join(msg[1:]))
                m.close()
                dirty = True
            elif m.is_open and msg and msg[0] == "stick" and len(msg) >= 3:
                d = stick.feed(int(msg[1]), int(msg[2]), now)
                if d == "up":
                    m.move(-1)
                elif d == "down":
                    m.move(1)
                elif d in ("left", "right"):
                    m.change(1 if d == "right" else -1, now)
                dirty = dirty or d is not None
            elif m.is_open and msg and msg[0] == "btn" and len(msg) >= 3:
                bid, e = int(msg[1]), int(msg[2])
                if e == EV_CLICK_RELEASE and bid == BTN_A:
                    m.select(now)
                    dirty = True
                elif e == EV_CLICK_RELEASE and bid == BTN_B:
                    m.back(now)
                    dirty = True
                elif e == EV_CLICK_RELEASE and bid == BTN_PAUSE:
                    m.pause_save(now)
                    dirty = True
        if mav in r:
            d = mav.recv(4096)
            if m.on_mav(d, now) and m.is_open:
                dirty = True
        if m.is_open and now - last_ev > 2.0:
            # the stick stream (50 Hz) stopped: the bridge restarted or died
            log("no input from the bridge: closing")
            m.close()
            dirty = True
        m.tick(now)
        if m.cam_tick(now) and m.is_open:
            dirty = True
        while m.out:
            kind, payload = m.out.pop(0)
            out.sendto(raw(payload), ctl if kind == "ctl" else uplink)
            if kind == "mav" and m.out:
                time.sleep(0.01)    # paced, as SoloWebUtility2: the autopilot drops reads when flooded
        if now >= next_alive:
            next_alive = now + 1.0
            out.sendto(b"alive", ctl)
        if dirty or (m.is_open and now >= next_draw):
            # once a second while open (hdmi_osd hides it after 3 s of silence)
            out.sendto(raw(m.render(now)), osd)
            next_draw = now + 1.0
            dirty = False


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
