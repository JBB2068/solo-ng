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
#                 "close" on MENU_CTL_PORT.
#   hdmi_osd      draws what we send as "MENU" text on its extras port (OSD_EXTRAS_PORT).
#   web/settings_server.py   its whitelist (validate) and write_conf do every write
#                 to etc/openipc.conf, the same as the phone page.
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
import threading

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
import calib              # ArduPilot IMU / compass calibration (bin/calib.py)
import solo_holds         # stock mode: A / B holds in the Solo's extSettings.conf
import last_pos           # the vehicle's last known GPS position (bin/last_pos.py)

CAMERA_FLAG = "/var/run/solo-openipc-camera"
# --stock: run by bin/stock_menu.py in Solo (stock SoloLink) mode: only the pages that
# work there (OSD look, Controller, ArduPilot parameters, Status).
STOCK = "--stock" in sys.argv

# Stock mode: the Solo's A / B settings (clicks over shotmanager's app port, holds in its
# extSettings.conf): bin/solo_holds.py, shared with the phone page.
from solo_holds import SOLO_BTN, SOLO_BTN_OPTS, SOLO_HOLD_OPTS, solo_buttons


RC_STATUS = "/var/run/solo-openipc-rc.status"

DEFAULTS = {"MENU_PORT": "14670", "MENU_CTL_PORT": "14671", "MENU_MAV_PORT": "14672",
            "OSD_EXTRAS_PORT": "14591", "MAV_UPLINK_PORT": "14560", "GCS_SYSID": "255",
            "GCS_COMPID": "190", "TARGET_SYSID": "1", "MENU_INVERT_Y": "0",
            "LOG_DIR": "/log/solo-openipc", "CAL_PORT": "14673",
            "OSD_BATT_TYPE": "auto", "OSD_BATT_CELLS": "0", "OSD_MESSAGES": "1", "OSD_LINK": "1", "MENU_BUTTON": "preset1"}

VISIBLE = 9               # rows on screen (hdmi_osd draws up to 11)
STICK_ON = 330            # us from centre: a stick "press"
STICK_OFF = 180           # back below this: released
REPEAT_FIRST = 0.45       # s held before auto-repeat
REPEAT_EVERY = 0.16
BTN_A, BTN_B = 4, 5
BTN_PAUSE = 3           # Save to vehicle on the parameter pages
EV_CLICK_RELEASE = 2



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


CRC_EXTRA = {0: 50, 1: 124, 22: 220, 24: 24, 76: 152, 77: 143, 110: 84, 191: 92, 192: 36, 251: 170, 252: 44, 253: 83}
MSG_LEN = {0: 9, 1: 31, 22: 25, 24: 30, 76: 33, 77: 3, 110: 254, 191: 27, 192: 44, 251: 18, 252: 18, 253: 51}      # full payload length (v2 trims zeros)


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


def mav_frames(data, skip=()):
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
            if msgid in CRC_EXTRA and msgid not in skip:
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
        if msgid in CRC_EXTRA and msgid not in skip:
            body = bytes(d[i + 1:i + 6 + n])
            crc = x25(bytearray([CRC_EXTRA[msgid]]), x25(body))
            if crc == d[i + 6 + n] | d[i + 7 + n] << 8:
                out.append((msgid, d[i + 3], d[i + 4], bytes(d[i + 6:i + 6 + n])))
        i += 8 + n
    return out


# ------------------------------------------------------------------ menu model

class Choice(object):
    """A setting with a fixed list of values. where: "osd" (written at once),
    "conf" (openipc.conf on Save), "cam" (the camera on Save), "mode" (a MODE_BUTTONS slot)."""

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
if STOCK:       # the Solo's own sticks: losing them is the radio failsafe, not the GCS one
    PARAMS.insert([p.name for p in PARAMS].index("FS_GCS_ENABLE"), Param("FS_THR_ENABLE", "Radio loss action", options=[
        (0, "Off"), (1, "RTL"), (2, "Continue in Auto"), (3, "Land"), (4, "SmartRTL or RTL"),
        (5, "SmartRTL or Land"), (6, "Auto land or RTL"), (7, "Brake or Land")]))
GPS_FIX = {0: "no GPS", 1: "no fix", 2: "2D", 3: "3D", 4: "DGPS", 5: "RTK float", 6: "RTK fixed"}


def mbps(v):
    return "%.1f Mbps" % (int(v) / 1e6)


ONOFF = [("1", "On"), ("0", "Off")]
MODE_NAMES = ["STABILIZE", "ACRO", "ALT_HOLD", "AUTO", "GUIDED", "LOITER", "RTL", "CIRCLE",
              "LAND", "DRIFT", "SPORT", "FLIP", "AUTOTUNE", "POSHOLD", "BRAKE", "THROW",
              "GUIDED_NOGPS", "SMART_RTL", "FLOWHOLD", "FOLLOW", "ZIGZAG", "SYSTEMID", "AUTO_RTL"]
ARDUCOPTER_MODES = dict(zip([0, 1, 2, 3, 4, 5, 6, 7, 9, 11, 13, 14, 15, 16, 17, 18, 20, 21, 22, 23, 24, 25, 27], MODE_NAMES))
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
# Other button actions (bin/rc_bridge.py AUX_ACTIONS): landing gear, gripper, gimbal lock,
# servo 5-10 and RC override channel 5-8 low / mid / high.
AUX_OPTS = [("GEAR_UP", "Gear up"), ("GEAR_DOWN", "Gear down"), ("GRIPPER_OPEN", "Gripper open"),
            ("GRIPPER_CLOSE", "Gripper close"), ("GIMBAL_LOCK", "Gimbal lock (toggle)")] + \
           [("SERVO%d_%s" % (n, l), "Servo %d %s" % (n, l.lower())) for n in range(5, 11)
            for l in ("LOW", "MID", "HIGH")] + \
           [("RC%d_%s" % (n, l), "RC%d %s" % (n, l.lower())) for n in range(5, 9)
            for l in ("LOW", "MID", "HIGH")]
MODE_OPTS = MODE_OPTS + AUX_OPTS
PLANE_MODE_OPTS = PLANE_MODE_OPTS + AUX_OPTS
MODE_BTN_NAMES = [("a", "A"), ("b", "B"), ("loiter", "Pause"), ("rtl", "Home")]
TRIG_NAMES = [("press", "click"), ("short", "short hold"), ("long", "long hold")]


FEC_OPTS = ["1/1", "1/2", "2/3", "4/6", "8/12"]   # uplink k/n (openipc.conf MAV_FEC_K / MAV_FEC_N)
# Camera video link (openipc.conf VIDEO_FEC, bin/fec_ctl.py): adaptive FEC, OpenIPC alink
# (bitrate + MCS + FEC) or a fixed FEC k/n.
VIDEO_FEC_OPTS = [("auto", "Adaptive FEC"), ("alink", "Adaptive link (alink)"), ("8/9", "Fixed 8/9"), ("8/10", "Fixed 8/10"),
                  ("8/12", "Fixed 8/12"), ("8/14", "Fixed 8/14"), ("8/16", "Fixed 8/16")]
FEC_STATUS = "/var/run/solo-openipc-fec"


def build_pages(camera):
    """{page id: (title, [items])}"""
    pages = {}
    main = [Page("video", "Ground station"),
            Page("camera", "Camera (air side)"),
            Page("osd", "OSD look"),
            Page("buttons", "Flight mode buttons"),
            Page("plane_buttons", "Plane mode buttons"),
            Page("ctrl", "Controller"),
            Page("params", "ArduPilot parameters"),
            Page("calib", "Calibration"),
            Page("lastpos", "Last position"),
            Page("status", "Status"),
            Action("Close", "close")]
    pages["main"] = ("Solo-NG settings", main)
    # Ground station (Jon, 2026-12-14): the phone page's radio link settings. The link channel
    # changes on the camera first (over the tunnel), then here, so the two ends stay together.
    # More than one camera (Jon, 2026-12-15): the choice only shows with two or more.
    try:
        cams = cam.cameras()[0]
    except Exception as e:      # never keep the menu from opening
        log("cameras: %s" % e)
        cams = []
    sel = [Choice("CAMERA_SEL", "Camera", [(str(i), c["name"]) for i, c in enumerate(cams)], "link",
                  "link moves to it")] if len(cams) > 1 else []
    pages["video"] = ("Ground station", sel + [
        Choice("CAMERA_CHANNEL", "Link channel", [(c, "%s (%d MHz)" % (c, 5000 + 5 * int(c)))
                                                  for c in cam.LINK_CHANNELS], "link", "camera too"),
        Choice("MAV_MCS", "Uplink MCS", [(str(n), "MCS %d%s" % (n, " (longest range)" if n == 0 else ""))
                                         for n in range(8)], "link", "link restarts"),
        Choice("MAV_FEC", "Uplink FEC", [(f, f.replace("/", " / ")) for f in FEC_OPTS], "link",
               "link restarts"),
        Choice("VIDEO_FEC", "Video link", VIDEO_FEC_OPTS, "link", "applies at once"),
        Info("Video FEC / MCS now", lambda m: m.video_fec_text()),
        Choice("RC_RATE_HZ", "Stick rate", [(str(n), "%d Hz" % n) for n in (20, 25, 30, 40, 50, 100)], "link",
               "sticks restart"),
        Info("Bandwidth", lambda m: m.cfg.get("BANDWIDTH", "")),
        Info("Link ID", lambda m: m.staged.get("LINK_ID", m.cfg.get("LINK_ID", ""))),
        Action("New link ID", "new_link_id"),
        Info("Camera radio", lambda m: m.cam_link_text()),
        Info("Video signal", lambda m: m.link_text()),
        Action("Save", "save")])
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
        Choice("OSD_BATT_TYPE", "Battery %", [("auto", "Flight ctrl"), ("lipo", "LiPo"),
                                              ("liion", "Li-ion")], "osd"),
        Choice("OSD_BATT_CELLS", "Battery cells", [("0", "Auto")] + [(str(i), "%dS" % i) for i in range(1, 15)], "osd"),
        Choice("OSD_TEXT_SIZE", "Text size", [("s", "Small"), ("m", "Medium"), ("l", "Large")], "osd"),
        Choice("OSD_BG", "Panels", [("dark", "Dark"), ("grey", "Grey"), ("blue", "Blue"),
                                    ("none", "None (text only)")], "osd"),
        Choice("OSD_OPACITY", "Opacity", [(str(p), "%d %%" % p) for p in range(10, 101, 5)], "osd"),
        Choice("OSD_MESSAGES", "Messages bar", ONOFF, "osd"),
        Choice("OSD_LINK", "Wi-Fi link panel", ONOFF, "osd")])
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
    ctrl = [Choice("VEHICLE", "At power-on", [("camera", "OpenIPC 5 GHz"), ("solo", "Stock SoloLink"),
                                               ("ask", "Ask at bootup")],
                   "conf", "next power-on"),
            Choice("IDLE_SLEEP_MIN", "Screen sleep", [("0", "Never")] + [(str(n), "%d min" % n) for n in (5, 10, 20, 30, 60)],
                   "conf", "sticks restart"),
            Choice("DVR_AUTO_ARM", "Record when armed", ONOFF, "conf", "sticks restart"),
            Choice("CAM_MAX_POWER_ARMED", "Camera max power armed", ONOFF, "conf", "sticks restart"),
            Choice("MENU_BUTTON", "Menu button (hold)", [("preset1", "Preset 1"), ("preset2", "Preset 2"),
                                                         ("camera", "Camera")], "conf", "sticks restart"),
            Action("Save", "save"),
            Action("Use Browser Setup", "settings", "video pauses")]
    pages["ctrl"] = ("Controller", ctrl)
    if STOCK:
        pages["main"] = ("Solo settings", [Page("osd", "OSD look"),
                                           Page("solo_buttons", "Controller buttons"), Page("ctrl", "Controller"),
                                           Page("params", "ArduPilot parameters"), Page("calib", "Calibration"),
                                           Page("lastpos", "Last position"), Page("status", "Status"),
                                           Action("Close", "close")])
        pages["ctrl"] = ("Controller", [ctrl[0], Action("Save", "save"),
                                        Info("Phone settings page", lambda m: "10.1.1.1/controller")])
        pages["solo_buttons"] = ("Controller buttons", [
                                        Choice("SOLO_BTN_A", "A click", SOLO_BTN_OPTS, "shotbtn", "on the Solo"),
                                        Choice("SOLO_A_SHORT", "A short hold", SOLO_HOLD_OPTS, "shotbtn", "2 s, on the Solo"),
                                        Choice("SOLO_A_LONG", "A long hold", SOLO_HOLD_OPTS, "shotbtn", "3 s, on the Solo"),
                                        Choice("SOLO_BTN_B", "B click", SOLO_BTN_OPTS, "shotbtn", "on the Solo"),
                                        Choice("SOLO_B_SHORT", "B short hold", SOLO_HOLD_OPTS, "shotbtn", "2 s, on the Solo"),
                                        Choice("SOLO_B_LONG", "B long hold", SOLO_HOLD_OPTS, "shotbtn", "3 s, on the Solo"),
                                        Choice("MENU_BUTTON", "This menu (hold)", ctrl[4].options, "conf", "at once"),
                                        Action("Save", "save")])
    pages["params"] = ("ArduPilot parameters", list(PARAMS) + [
        Page("params_all", "All parameters"),
        Action("Save to vehicle", "save")])
    # Last known position (Jon, 2026-12-15): read-only, from bin/last_pos.py's file.
    pages["lastpos"] = ("Last position", [
        Info("Latitude", lambda m: m.lastpos("lat")),
        Info("Longitude", lambda m: m.lastpos("lon")),
        Info("Altitude", lambda m: m.lastpos("alt")),
        Info("Recorded", lambda m: m.lastpos("time")),
        Info("Age", lambda m: m.lastpos("age")),
        Info("GPS", lambda m: m.lastpos("gps")),
        Info("Vehicle then", lambda m: m.lastpos("armed")),
        Info("Map link", lambda m: "10.1.1.1/controller")])
    pages["status"] = ("Status", [
        Info("Mode", lambda m: "Solo-NG, OpenIPC camera"),
        Info("Video signal", lambda m: m.link_text()),
        Info("Video FEC / lost", lambda m: m.fec_text()),
        Info("Controller CPU", lambda m: m.ctrl_temp()),
        Info("Channel / link ID", lambda m: "%s / %s" % (m.channel(), m.cfg.get("LINK_ID", ""))),
        Info("Sticks", lambda m: m.rc_text())])
    if STOCK:
        pages["status"] = ("Status", [Info("Mode", lambda m: "Solo (stock SoloLink)"),
                                      Info("Vehicle", lambda m: m.vehicle_text()),
                                      Info("Battery", lambda m: m.battery_text()),
                                      Info("GPS", lambda m: m.gps_text()),
                                      Info("Controller CPU", lambda m: m.ctrl_temp())])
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
        self.cam_kind = ""        # "get" / "set" / "link"
        self.link_force = False   # Ground station: camera didn't answer, next Save = controller only
        self.solo_btn = {}        # stock mode: the Solo's A / B settings (solo_buttons)
        self.veh = {}             # stock mode, while open: message id -> (payload, time), for Status
        # ArduPilot calibration (bin/calib.py); also driven by the phone page over CAL_PORT
        self.cal = calib.Calib(lambda f: self.out.append(("mav", f)), self.mav.sysid, self.mav.compid,
                               self.tsys, self.tcomp)

    # -- values
    def value(self, it):
        if isinstance(it, Param):
            name, scale = self.pname(it)
            v = self.staged[name] if name in self.staged else self.params.get(name, (None, 0))[0]
            return None if v is None else v / scale
        if it.key in self.staged:
            return self.staged[it.key]
        if it.where == "cam":
            return self.cam.get(it.key) or None
        if it.where == "shotbtn":
            return self.solo_btn.get(it.key)
        if it.where in ("mode", "plane_mode"):
            b, t = it.key.split(".")
            key = "PLANE_MODE_BUTTONS" if it.where == "plane_mode" else "MODE_BUTTONS"
            return self.mode_buttons(key).get(b, {}).get(t, "")
        if it.key == "MAV_FEC":
            return "%s/%s" % (self.cfg.get("MAV_FEC_K", "1"), self.cfg.get("MAV_FEC_N", "1"))
        if it.key == "CAMERA_CHANNEL":
            return self.cfg.get("CAMERA_CHANNEL") or self.cfg.get("CHANNEL", "")
        if it.key == "CAMERA_SEL":
            return str(cam.cameras()[1])
        if it.key == "VIDEO_FEC":
            return self.cfg.get("VIDEO_FEC") or "auto"
        return self.cfg.get(it.key, "")

    def mode_buttons(self, key="MODE_BUTTONS"):
        if ss is not None:
            return ss.settings_view(self.cfg)[key]
        return {}

    def page_def(self, page):
        if page == "calib":
            return ("Calibration", self.calib_rows())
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

    def calib_rows(self):
        """The Calibration page: what can start now, or what the running one needs."""
        c = self.cal
        st = {"idle": "ready", "starting": "starting", "side": "side %d of 6" % c.step,
              "sampling": "measuring", "running": "running", "restarting": "restarting", "done": "done", "failed": "failed"}[c.state]
        rows = [Info("Status", lambda m: st if m.cal.present(time.time()) or m.cal.busy() else "no vehicle heard")]
        if c.kind == "mag":
            rows += [Info(n, (lambda v: lambda m: v)(v)) for n, v in c.mag_lines()]
        if c.state == "side":
            rows += [Action("In place: measure", "cal_next", "side %d of 6" % c.step), Action("Cancel", "cal_cancel")]
        elif c.state == "restarting":
            pass
        elif c.busy():
            rows += [Action("Cancel", "cal_cancel")]
        else:
            rows += [Action("Level (flat surface)", "cal_level", "a second"),
                     Action("IMU (6 sides)", "cal_accel", "about 2 min"),
                     Action("Compass (rotate)", "cal_mag", "a few minutes"),
                     Action("Reboot autopilot", "cal_reboot")]
        return rows

    def cal_do(self, action, now):
        err = self.cal.do(action, now)
        if err:
            self.say("Calibration: %s" % err, "b", now)
        else:
            self.status = ("", "")
            log("calibration %s" % action)
        self.cal_cursor()

    def alive(self):
        """To the bridge, every second. A calibration takes minutes without a button: the menu stays
        open for it, and while the autopilot restarts after it."""
        if self.cal.state == "restarting":
            return "alive restart"
        return "alive busy" if self.cal.busy() else "alive"

    def cal_cursor(self):
        """On the Calibration page, while one runs: the cursor on its first action."""
        if self.page != "calib":
            return
        items = self.items()
        if self.cal.busy():
            self.sel = ([i for i, it in enumerate(items) if isinstance(it, Action)] or [0])[0]
        self.sel = min(self.sel, len(items) - 1)

    def cal_request(self, line, now):
        """The phone page (settings_server.py, CAL_PORT): "status" or an action -> JSON."""
        import json
        action = (line.split() + ["status"])[1] if line.startswith("cal") else "status"
        err = None
        if action != "status":
            err = self.cal.do(action, now)
            log("calibration %s from the phone page%s" % (action, ": " + err if err else ""))
            self.cal_cursor()
        d = self.cal.view(now)
        d["ok"], d["error"] = err is None, err or ""
        return json.dumps(d)

    def param_progress(self):
        return "%d / %s" % (len(self.params), self.param_count or "?")

    # -- status texts for Info rows
    def channel(self):
        """The channel in use: CAMERA_CHANNEL in camera mode (lib.sh camera_channel)."""
        if self.camera and self.cfg.get("CAMERA_CHANNEL"):
            return self.cfg["CAMERA_CHANNEL"]
        return self.cfg.get("CHANNEL", "")

    def cam_link_text(self):
        """Whether the camera is on the saved channel / width / link ID (bin/camera.py --sync)."""
        run = cam.link_running()
        if run is None:
            return "--"
        if not cam.link_changes(cam.link_wanted(self.cfg), run):
            return "in step, ch %s" % run["CAMERA_CHANNEL"]
        return "moving from ch %s" % run["CAMERA_CHANNEL"]

    def lastpos(self, what):
        p = last_pos.read()
        if p is None:
            return "No position yet" if what == "lat" else "--"
        if what == "lat":
            return "%.7f" % p["lat"]
        if what == "lon":
            return "%.7f" % p["lon"]
        if what == "alt":
            if p.get("alt_rel") is not None:
                return "%.1f m above home" % p["alt_rel"]
            return "%.1f m MSL" % p["alt_msl"] if p.get("alt_msl") is not None else "--"
        if what == "time":
            return last_pos.time_text(p.get("time"))
        if what == "age":
            return last_pos.age_text(p.get("time")) or "--"
        if what == "gps":
            return "%s, %s sats" % (p["fix_name"] or "--", "--" if p.get("sats") is None else p["sats"])
        if what == "armed":
            return "armed (flying)" if p.get("armed") else "disarmed"
        return ""

    def veh_msg(self, msgid):
        p, t = self.veh.get(msgid, (None, 0))
        return p if p is not None and time.time() - t < 5 else None

    def vehicle_text(self):
        p = self.veh_msg(0)
        if p is None:
            return "no heartbeat"
        mode = struct.unpack("<I", p[:4])[0]
        name = ARDUCOPTER_MODES.get(mode, "mode %d" % mode)
        return "%s, %s" % ("ARMED" if bytearray(p)[6] & 128 else "disarmed", name.replace("_", " "))

    def battery_text(self):
        p = self.veh_msg(1)
        if p is None:
            return "--"
        mv, pct = struct.unpack("<H", p[14:16])[0], struct.unpack("<b", p[30:31])[0]
        if mv == 0xFFFF:
            return "--"
        return "%.1f V%s" % (mv / 1000.0, ", %d %%" % pct if pct >= 0 else "")

    def gps_text(self):
        p = self.veh_msg(24)
        if p is None:
            return "--"
        fix, sats = bytearray(p)[28], bytearray(p)[29]
        return "%s, %s sats" % (GPS_FIX.get(fix, "fix %d" % fix), "--" if sats == 255 else sats)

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

    def video_fec_text(self):
        """The camera's video FEC as bin/fec_ctl.py last saw it."""
        try:
            d = dict(l.split("=", 1) for l in open(FEC_STATUS).read().split("\n") if "=" in l)
        except IOError:
            return "--"
        if d.get("active") != "1":
            return "--"
        if d.get("connected") != "1":
            return "camera not reached"
        cam = (d.get("camera") or "--").replace("mcs", "MCS ")
        return cam + ((", score " + d["score"]) if d.get("score") else "")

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
        if self.cal.busy():
            self.go("calib")          # it was closed in the middle of a calibration
            self.cal_cursor()
        if STOCK:
            self.solo_btn_get()
        else:
            self.cam_get(now, quiet=True)

    def solo_btn_get(self):
        try:
            self.solo_btn = solo_buttons()
        except (socket.error, struct.error) as e:
            self.solo_btn = {}
            log("Solo buttons: %s" % e)

        def holds():
            # the holds come over SSH (a second or two), so not in the drawing loop
            try:
                self.solo_btn.update(solo_holds.get())
            except solo_holds.SoloError as e:
                log("Solo button holds: %s" % e)
        t = threading.Thread(target=holds)
        t.daemon = True
        t.start()

    def close(self):
        self.is_open = False
        self.staged = {}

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
        self.staged, self.warned, self.link_force = {}, False, False
        self.reload()
        if page == "camera":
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
        if it.where == "osd":
            self.write_conf({it.key: nv}, now, quiet=True)
            self.say("%s: %s" % (it.label, it.show(nv)), "g", now)
            return
        self.staged[it.key] = nv
        self.warned = False
        clash = None
        if it.key == "CAMERA_CHANNEL":
            try:
                clash = cam.channel_clash(nv)
            except Exception as e:
                log("channel_clash: %s" % e)
        if clash:
            self.say("%s: both on = interference" % clash, "w", now)
        elif it.note:
            self.say("Save to apply (%s)" % it.note, "", now)

    def select(self, now):
        it = self.items()[self.sel]
        if isinstance(it, Page):
            self.go(it.label, now)
        elif isinstance(it, Action) and it.fn.startswith("cal_"):
            self.cal_do(it.fn[4:], now)
        elif isinstance(it, Action):
            getattr(self, "act_" + it.fn)(now)
        elif isinstance(it, (Choice, Param)):
            self.change(1, now)

    def can_save(self):
        return any(isinstance(it, Action) and it.fn == "save" for it in self.items())

    def pause_save(self, now):
        """Pause click (Jon, 2026-12-08): the page's Save, on every page that has one.
        On the Calibration page it confirms an IMU side, as A on "In place" does."""
        if self.page == "calib" and self.cal.state == "side":
            self.cal_do("next", now)
        elif self.can_save():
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

    def act_cam_get(self, now):
        self.drop_staged()
        self.cam_get(now)

    def drop_staged(self):
        if self.staged:
            log("reload: dropped unsaved %s" % ", ".join(sorted(str(k) for k in self.staged)))
        self.staged = {}
        self.warned = False

    def act_new_link_id(self, now):
        """Ground station page: a random link ID of this controller's own, staged for Save
        (which moves the camera to it first, as a new channel)."""
        self.staged["LINK_ID"] = str(cam.new_link_id([self.cfg.get("LINK_ID", "")]))
        self.warned = False
        self.say("Save to apply (camera too)", "", now)

    def act_settings(self, now):
        self.say("Browser setup: video pauses", "w", now)
        spawn(["sh", BASE + "/settings-mode.sh", "on"])

    def act_save(self, now):
        if not self.staged:
            self.say("Nothing changed", "", now)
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
            self.save_link(now)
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
        if self.page in ("ctrl", "solo_buttons"):
            btn = dict((k, v) for k, v in self.staged.items() if k in SOLO_BTN or k in solo_holds.KEYS)
            if btn:
                got = {}
                try:
                    click = dict((k, v) for k, v in btn.items() if k in SOLO_BTN)
                    hold = dict((k, v) for k, v in btn.items() if k in solo_holds.KEYS)
                    if click:
                        got.update(solo_buttons(values=click))
                    if hold:
                        got.update(solo_holds.set_holds(hold))
                except (socket.error, struct.error, ValueError, solo_holds.SoloError) as e:
                    self.say("Not saved: %s" % e, "b", now)
                    return
                self.solo_btn.update(got)
                if [k for k in btn if got.get(k) != btn[k]]:
                    self.say("The Solo did not take it", "b", now)
                    return
                for k in btn:
                    del self.staged[k]
                if not self.staged:
                    self.say("Saved on the Solo", "g", now)
                    return
            if self.write_conf(dict(self.staged), now):
                restart = not STOCK and any(k in self.staged for k in ("IDLE_SLEEP_MIN", "DVR_AUTO_ARM", "CAM_MAX_POWER_ARMED", "MENU_BUTTON"))
                later = "VEHICLE" in self.staged
                self.staged = {}
                self.say("Saved" + (": the sticks restart now" if restart else ": next power-on" if later else ""), "g", now)
                if restart:
                    spawn(["sh", BASE + "/settings-mode.sh", "apply"])

    def save_link(self, now):
        """Ground station page. A new link channel goes to the camera first (its radio restarts
        on it), then to openipc.conf and this radio; if the camera doesn't answer, a second
        Save changes the controller only (for a camera already moved to that channel).
        A new link ID goes the same way. Another camera chosen: the link moves to the one
        it is on (nothing is sent to a camera)."""
        sel = self.staged.pop("CAMERA_SEL", None)
        if sel is not None and int(sel) != cam.cameras()[1]:
            try:
                vals = cam.choose(int(sel))
            except cam.Bad as e:
                self.say("Not switched: %s" % e, "b", now)
                return
            if not self.write_conf(vals, now):
                return
            self.cam = {}       # the other camera's settings
            self.say("%s chosen: link restarts" % cam.cameras()[0][int(sel)]["name"], "g", now)
            if self.camera:
                spawn(["sh", BASE + "/settings-mode.sh", "relink"])
            if not self.staged:
                return
        ch = self.staged.get("CAMERA_CHANNEL")
        if ch is not None and ch == (self.cfg.get("CAMERA_CHANNEL") or self.cfg.get("CHANNEL")):
            del self.staged["CAMERA_CHANNEL"]       # stepped away and back: unchanged
            ch = None
        lid = self.staged.get("LINK_ID")
        if lid is not None and lid == self.cfg.get("LINK_ID"):
            del self.staged["LINK_ID"]
            lid = None
        if (ch is not None or lid is not None) and self.camera and not self.link_force:
            if self.cam_job is not None:
                self.say("Camera busy: try again", "w", now)
                return
            want = cam.link_wanted(dict(self.cfg, **dict((k, self.staged[k]) for k in
                                                         ("CAMERA_CHANNEL", "LINK_ID") if k in self.staged)))
            changes = cam.link_changes(want, cam.link_running() or cam.link_wanted(self.cfg))
            if changes:
                self.cam_kind = "link"
                self.cam_job = cam.Job(cam.set_, changes, dict(self.cam))
                self.say("Moving the camera to %s..." % ("channel %s" % ch if ch else "link ID %s" % lid), "", now)
                return
        self.link_conf(now)

    def link_conf(self, now):
        """Write the Ground station page to openipc.conf and restart what uses it."""
        st = dict(self.staged)
        if not st:
            self.say("Nothing changed", "", now)
            return
        conf = dict((k, v) for k, v in st.items() if k != "MAV_FEC")
        if "MAV_FEC" in st:
            conf["MAV_FEC_K"], conf["MAV_FEC_N"] = st["MAV_FEC"].split("/")
        if not self.write_conf(conf, now):
            return
        self.staged, self.link_force = {}, False
        radio = [k for k in st if k in ("CAMERA_CHANNEL", "MAV_MCS", "MAV_FEC")]
        if ("CAMERA_CHANNEL" in st or "LINK_ID" in st) and self.camera:
            try:
                cam.write_running(cam.link_wanted(self.cfg))     # the camera is there now
            except (IOError, OSError) as e:
                log("camera-link.conf: %s" % e)
            self.say("Saved: link restarts on %s" % ("channel %s" % st["CAMERA_CHANNEL"] if "CAMERA_CHANNEL" in st
                                                     else "link ID %s" % st["LINK_ID"]), "g", now)
            spawn(["sh", BASE + "/settings-mode.sh", "relink"])
        elif radio and self.camera:
            self.say("Saved: the uplink restarts now", "g", now)
            spawn(["sh", BASE + "/settings-mode.sh", "radio"])
        elif "RC_RATE_HZ" in st:
            self.say("Saved: the sticks restart now", "g", now)
            spawn(["sh", BASE + "/settings-mode.sh", "apply"])
        else:
            self.say("Saved", "g", now)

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
        if kind == "link":
            if ok:
                self.cam.update(job.args[0])
                log("camera link %s" % res)
                self.link_conf(now)
            else:
                self.link_force = True
                self.say("Camera: %s. Save again: controller only" % res, "b", now)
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

    def on_mav(self, data, now):
        changed = False
        show = STOCK and self.is_open
        for msgid, sysid, compid, p in mav_frames(data, () if show else (1, 24)):
            if show and msgid in (0, 1, 24) and sysid == self.tsys and compid == self.tcomp:
                self.veh[msgid] = (p, now)
                if msgid != 0:
                    continue
            self.cal.on_frame(msgid, sysid, compid, p, now)
            if msgid == 22 and sysid == self.tsys:      # PARAM_VALUE
                self.on_param(p, now)
                changed = True
                continue
            if msgid == 110 and sysid == self.tsys:     # FILE_TRANSFER_PROTOCOL (MAVFTP)
                if self.fetch is not None and self.fetch.ftp is not None:
                    self.fetch.ftp.on_reply(p, now)
                    changed = True
                continue
        if self.cal.changed:
            self.cal.changed = False
            if self.page == "calib":
                changed = True
                self.cal_cursor()
        return changed

    def tick(self, now):
        self.cal.tick(now)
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
                if it.where == "cam" and v is None:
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
        elif self.page == "calib" and self.cal.msg:
            lines.append("S\t%s\t%s" % (clean(self.cal.msg), {"done": "g", "failed": "b", "side": "w"}.get(self.cal.state, "")))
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
    argv = [a for a in sys.argv if a != "--stock"]
    if len(argv) == 3 and argv[1] == "--dump":
        m = Menu(load_conf(), os.path.exists(CAMERA_FLAG))
        m.is_open = True
        if argv[2] != "main":
            m.go(argv[2])
        sys.stdout.write(m.render() + "\n")
        return
    cfg = load_conf()
    m = Menu(cfg, os.path.exists(CAMERA_FLAG))
    stick = Stick(cfg.get("MENU_INVERT_Y") == "1")
    ev = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ev.bind(("127.0.0.1", int(cfg["MENU_PORT"])))
    mav = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    mav.bind(("127.0.0.1", int(cfg["MENU_MAV_PORT"])))
    calq = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)    # phone page calibration
    calq.bind(("127.0.0.1", int(cfg["CAL_PORT"])))
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    osd = ("127.0.0.1", int(cfg["OSD_EXTRAS_PORT"]))
    ctl = ("127.0.0.1", int(cfg["MENU_CTL_PORT"]))
    uplink = ("127.0.0.1", int(cfg["MAV_UPLINK_PORT"]))
    log("menu up: events udp:%s, mavlink udp:%s, drawing -> %s" % (cfg["MENU_PORT"], cfg["MENU_MAV_PORT"], osd))
    next_alive = 0.0
    next_draw = 0.0
    last_ev = 0.0
    dirty = False
    while True:
        now = time.time()
        r = select.select([ev, mav, calq], [], [], max(0.0, min(next_alive, next_draw if m.is_open else next_alive) - now) + 0.01)[0]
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
        if calq in r:
            d, addr = calq.recvfrom(256)
            calq.sendto(raw(m.cal_request(text(d).strip(), now)), addr)
            dirty = dirty or m.is_open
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
            out.sendto(raw(m.alive()), ctl)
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
