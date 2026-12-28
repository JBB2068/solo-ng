#!/usr/bin/env python
# /opt/solo-openipc/web/settings_server.py  (stock Python 2.7 only)
#
# Phone settings page for the Solo-NG ground station, served on the SoloLink AP:
#   http://10.1.1.1/
# The AP only exists in settings mode (hold Preset 1 + Preset 2 for 3 s, or
# while no 5 GHz card is fitted), because the single Wi-Fi card is in monitor
# mode while video runs.
#
# Writes only /opt/solo-openipc/etc/openipc.conf (backup openipc.conf.bak-web)
# and the key files in /opt/solo-openipc/keys (old ones moved to keys/old-<time>/).
# Every value is checked against a whitelist before it is written. Changes take
# effect by restarting the Solo-NG scripts, never stock services.
#
# Trust boundary: the SoloLink AP's WPA2 password, plus SETTINGS_PIN in
# openipc.conf if set (sent by the page as the X-PIN header). Requests are only
# answered on SETTINGS_IP (the AP address) and 127.0.0.1.

import BaseHTTPServer
import SocketServer
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import time
import urllib

BASE = "/opt/solo-openipc"
CONF = BASE + "/etc/openipc.conf"
KEYDIR = BASE + "/keys"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "bin"))
import camera_fw       # which firmware belongs on which camera
import solo_holds      # stock mode: the Solo's A / B click and hold settings
import camera as cam   # the cameras this controller knows (each on its own link ID)
import drone_pkg       # the part of Solo Web Utility that runs on the Solo
import last_pos        # the vehicle's last known GPS position (finding a lost drone)
RC_STATUS = "/var/run/solo-openipc-rc.status"
SETTINGS_FLAG = "/var/run/solo-openipc-settings"
NG_FLAG = "/var/run/solo-openipc-ng"         # solo-ng-mode.sh: exists in Solo-NG mode
VIDEO_RUN = "/var/run/solo-openipc-video.run"
CAMERA_FLAG = "/var/run/solo-openipc-camera"  # Solo-NG with an OpenIPC camera, no Solo
CAMERA_FLASH_FLAG = "/var/run/solo-openipc-flash-camera"
# VEHICLE in openipc.conf (docs/vehicle-choice.md): how the controller starts at power-on.
#   solo = Stock SoloLink, camera = OpenIPC 5 GHz (WFB-NG, needs the WLE200NX),
#   ask = choose on the controller screen (bin/boot_ask.py). An old saved solo_ng
#   (WFB-NG with the Solo, deleted 2026-12-13) reads as solo.
VEHICLES = ["solo", "camera", "ask"]
# VIDEO_FEC (bin/fec_ctl.py, docs/video-fec.md): auto = adaptive FEC, alink = OpenIPC adaptive
# link (bitrate, MCS and FEC), or a fixed camera FEC k/n.
VIDEO_FECS = ["auto", "alink", "8/9", "8/10", "8/12", "8/14", "8/16"]
FEC_STATUS = "/var/run/solo-openipc-fec"
PORT = 8080
WEB_FRONT = "/opt/solo-openipc/bin/web_front"

# Channels the page accepts (the camera uses 5 GHz: the WLE200NX).
CHANNELS = [str(c) for c in range(1, 14)] + ["36", "40", "44", "48", "149", "153", "157",
                                              "161", "165"]
RC_SOURCES = ["roll", "pitch", "throttle", "yaw", "mode", "tilt", "paddle", "pause",
              "release", "ignore"]
# Fly is not configurable (click Loiter, hold arm / take off / land) and LAND can't
# be put on a button: landing in place is Fly hold only (Jon, 2026-12-08).
MODE_BTNS = ["rtl", "loiter", "a", "b"]
MODE_TRIGGERS = ["press", "short", "long"]
# ArduCopter modes a button can select (bin/rc_bridge.py's list without LAND), plus
# slot1..slot6 = a FLTMODE slot on the RC "mode" channel.
COPTER_MODES = ["STABILIZE", "ACRO", "ALT_HOLD", "AUTO", "GUIDED", "LOITER", "RTL", "CIRCLE",
                "DRIFT", "SPORT", "FLIP", "AUTOTUNE", "POSHOLD", "BRAKE", "THROW",
                "GUIDED_NOGPS", "SMART_RTL", "FLOWHOLD", "FOLLOW", "ZIGZAG", "SYSTEMID", "AUTO_RTL"]
PLANE_MODES = ["MANUAL", "CIRCLE", "STABILIZE", "TRAINING", "ACRO", "FBWA", "FBWB", "CRUISE",
               "AUTOTUNE", "AUTO", "RTL", "LOITER", "TAKEOFF", "AVOID_ADSB", "GUIDED",
               "QSTABILIZE", "QHOVER", "QLOITER", "QLAND", "QRTL", "QAUTOTUNE", "QACRO", "THERMAL"]
# Other button actions (bin/rc_bridge.py AUX_ACTIONS): landing gear, gripper, gimbal lock,
# servo 5-10 and RC override channel 5-8 low / mid / high.
AUX_OPTS = [("GEAR_UP", "Gear up"), ("GEAR_DOWN", "Gear down"), ("GRIPPER_OPEN", "Gripper open"),
            ("GRIPPER_CLOSE", "Gripper close"), ("GIMBAL_LOCK", "Gimbal lock (toggle)")] + \
           [("SERVO%d_%s" % (n, l), "Servo %d %s" % (n, l.lower())) for n in range(5, 11)
            for l in ("LOW", "MID", "HIGH")] + \
           [("RC%d_%s" % (n, l), "RC%d %s" % (n, l.lower())) for n in range(5, 9)
            for l in ("LOW", "MID", "HIGH")]
MODE_VALUES = [""] + COPTER_MODES + ["slot%d" % i for i in range(1, 7)] + [v for v, _ in AUX_OPTS]
PLANE_MODE_VALUES = [""] + PLANE_MODES + ["slot%d" % i for i in range(1, 7)] + [v for v, _ in AUX_OPTS]
# HDMI OSD look. OSD_STYLE panels = bin/hdmi_osd (SoloWebUtility2's overlay),
# classic = bin/osd.py; both re-read openipc.conf within 2 s ("" = from OSD_UNITS).
# OSD and OSD_STYLE take effect at the next Solo-NG start.
OSD_CHOICES = {
    "OSD": ["0", "1"],
    "DVR_AUTO_ARM": ["0", "1"],
    "CAM_MAX_POWER_ARMED": ["0", "1"],
    "OSD_STYLE": ["panels", "classic"],
    "OSD_UNITS": ["metric", "imperial"],
    "OSD_DIST_UNIT": ["", "m", "ft"],
    "OSD_SPEED_UNIT": ["", "kmh", "ms", "mph", "kn"],
    "OSD_BATT_TYPE": ["auto", "lipo", "liion"],
    "OSD_MESSAGES": ["1", "0"],
    "OSD_LINK": ["1", "0"],
    "OSD_BATT_CELLS": [str(i) for i in range(15)],
    "OSD_TEXT_SIZE": ["s", "m", "l"],
    "OSD_BG": ["none", "dark", "grey", "blue"],
}
TEXT_RE = re.compile(r"^[A-Za-z0-9 .:_+-]{0,20}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9 .:_+-]{0,19}$")
MENU_BUTTONS = ["preset1", "preset2", "camera"]
FWD_RE = re.compile(r"^(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}):(\d{1,5})$")


def same(a, b):
    """Constant-time compare (hmac.compare_digest is missing before 2.7.7)."""
    if len(a) != len(b):
        return False
    r = 0
    for x, y in zip(a, b):
        r |= ord(x) ^ ord(y)
    return r == 0


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


# ------------------------------------------------------------------ config file

def read_conf():
    cfg = {}
    try:
        f = open(CONF)
    except IOError:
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


def write_conf(changes):
    """Replace KEY=value lines in place (keeping trailing comments); append new keys."""
    lines = open(CONF).read().split("\n")
    done = set()
    pat = re.compile(r'^([A-Z_][A-Z0-9_]*)=("[^"]*"|\'[^\']*\'|[^\s#]*)(.*)$')
    for i, line in enumerate(lines):
        m = pat.match(line)
        if m and m.group(1) in changes:
            k = m.group(1)
            lines[i] = "%s=%s%s" % (k, quote(changes[k]), m.group(3))
            done.add(k)
    for k in sorted(changes):
        if k not in done:
            lines.append("%s=%s" % (k, quote(changes[k])))
    shutil.copy2(CONF, CONF + ".bak-web")
    tmp = CONF + ".tmp"
    f = open(tmp, "w")
    f.write("\n".join(lines))
    f.flush()
    os.fsync(f.fileno())
    f.close()
    os.rename(tmp, CONF)


def quote(v):
    # validated values only contain [A-Za-z0-9 .:_+-]; quote when there is a space or empty
    return '"%s"' % v if (" " in v or v == "") else v


# ------------------------------------------------------------------ validation

class Bad(Exception):
    pass


def as_int(v, lo, hi, name):
    try:
        n = int(str(v).strip())
    except ValueError:
        raise Bad("%s: not a number" % name)
    if n < lo or n > hi:
        raise Bad("%s: must be %d..%d" % (name, lo, hi))
    return n


def choice(v, allowed, name):
    v = str(v)
    if v not in allowed:
        raise Bad("%s: not one of %s" % (name, ", ".join(allowed)))
    return v


def validate(d):
    """Map the page's JSON to openipc.conf values. Unknown keys are refused."""
    out = {}
    for k, v in d.items():
        if k in ("CHANNEL", "CAMERA_CHANNEL"):
            out[k] = choice(v, CHANNELS, k)
        elif k == "BANDWIDTH":
            out[k] = choice(v, ["HT20", "HT40+", "HT40-"], k)
        elif k == "LINK_ID":
            out[k] = str(as_int(v, 0, 16777215, k))
        elif k == "MAV_MCS":
            out[k] = str(as_int(v, 0, 7, k))
        elif k in ("MAV_FEC_K", "MAV_FEC_N"):
            out[k] = str(as_int(v, 1, 32, k))
        elif k == "VIDEO_FEC":
            out[k] = choice(v, VIDEO_FECS, k)
        elif k == "RC_RATE_HZ":
            out[k] = str(as_int(v, 20, 100, k))
        elif k == "RC_MAP":
            items = list(v)
            if len(items) != 8:
                raise Bad("RC_MAP needs 8 entries")
            out[k] = " ".join(choice(x, RC_SOURCES, "RC_MAP") for x in items)
        elif k == "RC_REVERSE":
            out[k] = " ".join(str(as_int(x, 1, 8, k)) for x in sorted(set(v)))
        elif k == "RC_TRIM":
            if len(v) != 8:
                raise Bad("RC_TRIM needs 8 entries")
            out[k] = " ".join(str(as_int(x, -300, 300, k)) for x in v)
        elif k == "RC_SCALE":
            if len(v) != 8:
                raise Bad("RC_SCALE needs 8 entries")
            out[k] = " ".join(str(as_int(x, 0, 200, k)) for x in v)
        elif k in ("MODE_BUTTONS", "PLANE_MODE_BUTTONS"):
            allowed_vals = PLANE_MODE_VALUES if k == "PLANE_MODE_BUTTONS" else MODE_VALUES
            parts = []
            for b in MODE_BTNS:
                trig = v.get(b) or {}
                if not isinstance(trig, dict):
                    raise Bad("%s %s: expected press/short/long" % (k, b))
                for t in MODE_TRIGGERS:
                    m = choice(trig.get(t, "") or "", allowed_vals, "%s %s %s" % (k, b, t))
                    if m:
                        parts.append("%s.%s:%s" % (b, t, m))
            out[k] = " ".join(parts)
        elif k == "IDLE_SCREEN":
            out[k] = choice(v, ["0", "1"], k)
        elif k == "IDLE_TEXT":
            v = str(v)
            if not TEXT_RE.match(v):
                raise Bad("IDLE_TEXT: up to 20 letters, digits, space . : _ + -")
            out[k] = v
        elif k == "IDLE_SLEEP_MIN":
            out[k] = str(as_int(v, 0, 240, k))
        elif k in ("BUTTON_LABEL_A", "BUTTON_LABEL_B"):
            v = str(v).strip()
            if not LABEL_RE.match(v):
                raise Bad("%s: up to 19 letters, digits, space . : _ + -" % k)
            out[k] = v
        elif k == "MENU_BUTTON":
            out[k] = choice(v, MENU_BUTTONS, k)
        elif k == "MAV_GCS_FWD":
            parts = str(v).replace(",", " ").split()
            if len(parts) > 4:
                raise Bad("MAV_GCS_FWD: at most 4 addresses")
            for hp in parts:
                m = FWD_RE.match(hp)
                if not m or not 1 <= int(m.group(2)) <= 65535 or \
                        any(int(x) > 255 for x in m.group(1).split(".")):
                    raise Bad("MAV_GCS_FWD: %s is not an address like 192.168.1.20:14550" % hp)
            out[k] = " ".join(parts)
        elif k == "VEHICLE":
            out[k] = choice(v, VEHICLES, k)
        elif k in OSD_CHOICES:
            out[k] = choice(v, OSD_CHOICES[k], k)
        elif k == "OSD_BG_OPACITY":
            out[k] = str(as_int(v, 0, 100, k))
        elif k == "OSD_OPACITY":
            out[k] = str(as_int(v, 10, 100, k))
        elif k == "SETTINGS_PIN":
            v = str(v)
            if not re.match(r"^[0-9]{0,8}$", v):
                raise Bad("SETTINGS_PIN: up to 8 digits")
            out[k] = v
        else:
            raise Bad("unknown setting %s" % k)
    k_ = int(out.get("MAV_FEC_K", 0) or 0)
    n_ = int(out.get("MAV_FEC_N", 0) or 0)
    if k_ and n_ and k_ > n_:
        raise Bad("MAV FEC: k must not be larger than n")
    return out


def settings_view(cfg):
    """The editable settings in the page's shape."""
    def ints(s, n, dflt):
        try:
            v = [int(x) for x in s.split()]
            return v if len(v) == n else [dflt] * n
        except ValueError:
            return [dflt] * n
    def parse_mb(raw, allowed_vals):
        mb = dict((b, dict((t, "") for t in MODE_TRIGGERS)) for b in MODE_BTNS)
        for item in raw.split():
            if ":" not in item:
                continue
            key, val = item.split(":", 1)
            b, _, t = key.lower().partition(".")
            b = "loiter" if b == "pause" else b
            t = t or "press"
            val = val.upper()
            if val.isdigit():
                val = "slot" + val if val != "0" else ""
            elif val.startswith("SLOT"):
                val = "slot" + val[4:]
            if b in mb and t in MODE_TRIGGERS and val in allowed_vals:
                mb[b][t] = val
        return mb
    mb = parse_mb(cfg.get("MODE_BUTTONS", "rtl.press:RTL loiter.press:BRAKE"), MODE_VALUES)
    pmb = parse_mb(cfg.get("PLANE_MODE_BUTTONS", "rtl.press:RTL loiter.press:LOITER a.press:FBWA a.short:CRUISE b.press:FBWB b.short:AUTO"), PLANE_MODE_VALUES)
    return {
        "CHANNEL": cfg.get("CHANNEL", "161"),
        "BANDWIDTH": cfg.get("BANDWIDTH", "HT20"),
        "LINK_ID": cfg.get("LINK_ID", "7669206"),
        "MAV_MCS": cfg.get("MAV_MCS", "0"),
        "MAV_FEC_K": cfg.get("MAV_FEC_K", "1"),
        "MAV_FEC_N": cfg.get("MAV_FEC_N", "2"),
        "RC_RATE_HZ": cfg.get("RC_RATE_HZ", "100"),
        "VIDEO_FEC": cfg.get("VIDEO_FEC", "auto") if cfg.get("VIDEO_FEC", "auto") in VIDEO_FECS else "auto",
        "RC_MAP": cfg.get("RC_MAP", "roll pitch throttle yaw mode tilt ignore paddle").split(),
        "RC_REVERSE": [int(x) for x in cfg.get("RC_REVERSE", "").split() if x.isdigit()],
        "RC_TRIM": ints(cfg.get("RC_TRIM", ""), 8, 0),
        "RC_SCALE": ints(cfg.get("RC_SCALE", ""), 8, 100),
        "MODE_BUTTONS": mb,
        "PLANE_MODE_BUTTONS": pmb,
        "IDLE_SCREEN": cfg.get("IDLE_SCREEN", "1"),
        "IDLE_TEXT": cfg.get("IDLE_TEXT", "Solo-NG GS"),
        "IDLE_SLEEP_MIN": cfg.get("IDLE_SLEEP_MIN", "10"),
        "DVR_AUTO_ARM": cfg.get("DVR_AUTO_ARM", "0"),
        "CAM_MAX_POWER_ARMED": cfg.get("CAM_MAX_POWER_ARMED", "0"),
        "BUTTON_LABEL_A": cfg.get("BUTTON_LABEL_A", ""),
        "BUTTON_LABEL_B": cfg.get("BUTTON_LABEL_B", ""),
        "MENU_BUTTON": cfg.get("MENU_BUTTON", "preset1") if cfg.get("MENU_BUTTON") in MENU_BUTTONS else "preset1",
        "MAV_GCS_FWD": cfg.get("MAV_GCS_FWD", ""),
        "VEHICLE": cfg.get("VEHICLE", "solo") if cfg.get("VEHICLE") in VEHICLES else "solo",
        "CAMERA_CHANNEL": cfg.get("CAMERA_CHANNEL", "161"),
        "OSD": cfg.get("OSD", "1"),
        "OSD_STYLE": cfg.get("OSD_STYLE", "panels"),
        "OSD_OPACITY": cfg.get("OSD_OPACITY", "65"),
        "OSD_UNITS": cfg.get("OSD_UNITS", "metric"),
        "OSD_DIST_UNIT": cfg.get("OSD_DIST_UNIT", ""),
        "OSD_SPEED_UNIT": cfg.get("OSD_SPEED_UNIT", ""),
        "OSD_BATT_TYPE": cfg.get("OSD_BATT_TYPE", "auto"),
        "OSD_BATT_CELLS": cfg.get("OSD_BATT_CELLS", "0"),
        "OSD_TEXT_SIZE": cfg.get("OSD_TEXT_SIZE", "m"),
        "OSD_BG": cfg.get("OSD_BG", "dark"),
        "OSD_BG_OPACITY": cfg.get("OSD_BG_OPACITY", "50"),
        "PIN_SET": bool(cfg.get("SETTINGS_PIN", "")),
    }


# ------------------------------------------------------------------ status

def tail(path, nbytes=4096):
    try:
        f = open(path)
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - nbytes))
        data = f.read()
        f.close()
        return data.split("\n")
    except IOError:
        return []


def wfb_stats(path):
    """Last PKT and RX_ANT lines of a wfb_rx -l log (wfb-ng 25.01 text format)."""
    # wfb_rx writes a block's RX_ANT lines BEFORE its PKT line, same timestamp
    pkt = None
    ants = {}
    cur_ts, cur = None, {}
    for line in tail(path, 8192):
        f = line.split("\t")
        if len(f) >= 3 and f[1] == "PKT":
            v = f[2].split(":")
            if len(v) >= 6:
                pkt = {"t": f[0], "all": v[0], "dec_err": v[2], "dec_ok": v[3],
                       "fec_rec": v[4], "lost": v[5], "bad": v[6] if len(v) > 6 else ""}
                ants = cur if cur_ts == f[0] else {}
        elif len(f) >= 5 and f[1] == "RX_ANT":
            if cur_ts != f[0]:
                cur_ts, cur = f[0], {}
            v = f[4].split(":")
            if len(v) >= 4:
                cur[f[3]] = {"freq": f[2], "pkts": v[0], "rssi_min": v[1],
                             "rssi_avg": v[2], "rssi_max": v[3]}
    return {"pkt": pkt, "ant": ants}


def status():
    cfg = read_conf()
    rc = {}
    for line in tail(RC_STATUS):
        if "=" in line:
            k, v = line.split("=", 1)
            rc[k] = v
    try:
        temp = int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000.0
    except (IOError, ValueError):
        temp = None
    try:
        ps = subprocess.Popen(["ps"], stdout=subprocess.PIPE).communicate()[0]
    except OSError:
        ps = ""
    procs = {}
    for name in ("rc_bridge.py", "wfb_rx", "wfb_tx", "gst-launch-0.10", "hostapd", "stm32"):
        procs[name] = sum(1 for l in ps.split("\n") if name in l)
    log_dir = cfg.get("LOG_DIR", "/log/solo-openipc")
    try:
        up = float(open("/proc/uptime").read().split()[0])
    except (IOError, ValueError):
        up = None
    return {
        "mode": "settings" if os.path.exists(SETTINGS_FLAG) else "normal",
        "solo_ng": os.path.exists(NG_FLAG),   # stock Solo mode when False
        "camera": os.path.exists(CAMERA_FLAG),  # Solo-NG with an OpenIPC camera
        "vehicle": cfg.get("VEHICLE", "solo") if cfg.get("VEHICLE") in VEHICLES else "solo",
        "video_running": os.path.exists(VIDEO_RUN),
        "card_5ghz": card_has_5ghz(),
        "card_channel_ok": card_can_tune(cfg.get("CHANNEL", "161")),
        "card_camera_channel_ok": card_can_tune(cfg.get("CAMERA_CHANNEL", "161")),
        "rc": rc,
        "video_link": wfb_stats(log_dir + "/wfb_rx-video.log"),
        "telemetry_link": wfb_stats(log_dir + "/wfb_rx-mav.log"),
        "temp_c": temp,
        "uptime_s": up,
        "procs": procs,
        "keys": key_info(),
        "camera_fw": camera_fw_info(),
        "video_fec": fec_status(),
        "last_position": last_pos.read(),
        "now": time.time() if last_pos.clock_ok(time.time()) else None,
    }


def fec_status():
    """bin/fec_ctl.py's status: mode, want, camera (k/n the camera reports), connected, error."""
    d = {}
    for line in tail(FEC_STATUS):
        if "=" in line:
            k, v = line.split("=", 1)
            d[k] = v
    return d


def camera_fw_info():
    files = []
    for n in camera_fw.staged():
        st = os.stat(os.path.join(camera_fw.DIR, n))
        files.append({"name": n, "for": camera_fw.CHIPS[camera_fw.chip_of(n)], "size": st.st_size,
                      "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))})
    return {"staged": bool(files), "files": files}


def phy_channels():
    """Usable (not disabled) channels of the Wi-Fi card: {channel: MHz}."""
    try:
        out = subprocess.Popen(["iw", "phy", "phy0", "info"],
                               stdout=subprocess.PIPE).communicate()[0]
    except OSError:
        return {}
    chans = {}
    for line in out.split("\n"):
        m = re.search(r"(\d+)(?:\.\d+)? MHz \[(\d+)\]", line)
        if m and "disabled" not in line:
            chans[m.group(2)] = int(m.group(1))
    return chans


def card_can_tune(channel):
    return str(channel) in phy_channels()


def card_has_5ghz():
    """True only for a card that can use 5 GHz (the WLE200NX), not the stock 2.4 GHz one."""
    return any(mhz >= 4900 for mhz in phy_channels().values())


def key_info():
    info = {}
    for name in ("gs.key", "drone.key"):
        p = os.path.join(KEYDIR, name)
        if os.path.isfile(p):
            data = open(p, "rb").read()
            info[name] = {"md5": hashlib.md5(data).hexdigest(), "bytes": len(data),
                          "mtime": time.strftime("%Y-%m-%d %H:%M", time.gmtime(os.path.getmtime(p)))}
    return info


def stash_keys():
    """Move current keys to keys/old-<time>/ before replacing them."""
    old = os.path.join(KEYDIR, "old-" + time.strftime("%Y%m%d-%H%M%S"))
    for name in ("gs.key", "drone.key"):
        p = os.path.join(KEYDIR, name)
        if os.path.isfile(p):
            if not os.path.isdir(old):
                os.makedirs(old)
            shutil.copy2(p, os.path.join(old, name))
    return old


def vehicle_armed():
    """Last known armed state from rc_bridge.py (kept over a link loss)."""
    try:
        return "veh_armed=1" in open("/var/run/solo-openipc-rc.status").read().split()
    except IOError:
        return False


ARMED_MSG = "vehicle is armed: the stick link can't be paused. Disarm first."


CAL_ACTIONS = ("level", "accel", "mag", "next", "cancel", "reboot")


def calib_query(action="status"):
    """Ask menu.py (bin/calib.py inside it) on CAL_PORT: "cal <action>" -> its JSON view.
    menu.py is the one MAVLink client on the controller in both modes."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(1.5)
    try:
        s.sendto("cal %s" % action, ("127.0.0.1", int(read_conf().get("CAL_PORT", "14673"))))
        return json.loads(s.recv(4096))
    except (socket.error, ValueError):
        return {"ok": False, "present": False, "busy": False, "state": "idle", "msg": "",
                "error": "calibration not available: the HDMI menu helper is not running "
                         "(MENU=1, and a vehicle connected)"}
    finally:
        s.close()


def run_bg(args):
    """Run a Solo-NG script detached, after this response has gone out."""
    devnull = open(os.devnull, "w")
    subprocess.Popen(["sh", "-c", "sleep 1; exec \"$@\"", "sh"] + args,
                     stdout=devnull, stderr=devnull, close_fds=True)
    devnull.close()


def dvr_dir():
    return read_conf().get("DVR_DIR", "/log/solo-openipc/dvr")


def tlog_dir():
    return read_conf().get("TLOG_DIR", "/log/solo-openipc/tlog")


def media_list(ddir, ext):
    files = []
    if os.path.isdir(ddir):
        for fn in os.listdir(ddir):
            if not fn.endswith(ext):
                continue
            p = os.path.join(ddir, fn)
            if os.path.isfile(p):
                st = os.stat(p)
                files.append({"name": fn, "size": st.st_size, "mtime": st.st_mtime})
    files.sort(key=lambda x: x["mtime"], reverse=True)
    free_mb = 0
    try:
        sv = os.statvfs(ddir if os.path.isdir(ddir) else "/log")
        free_mb = int(sv.f_bavail * sv.f_frsize // (1024 * 1024))
    except OSError:
        pass
    return {"dir": ddir, "free_mb": free_mb, "files": files}


def dvr_list():
    return media_list(dvr_dir(), ".ts")


def tlog_list():
    return media_list(tlog_dir(), ".tlog")


# Stock SoloLink mode: the stock controller software keeps its own telemetry log of the
# Solo in /log/solo.tlog (rotated .1 .. .9). Download only; they belong to the stock side.
STOCK_TLOG_RE = re.compile(r"^solo\.tlog(\.[0-9]+)?$")


def stock_tlog_list():
    files = []
    for fn in os.listdir("/log"):
        p = os.path.join("/log", fn)
        if STOCK_TLOG_RE.match(fn) and os.path.isfile(p):
            st = os.stat(p)
            files.append({"name": fn, "size": st.st_size, "mtime": st.st_mtime})
    files.sort(key=lambda x: x["mtime"], reverse=True)
    return {"files": files}


# Stock SoloLink mode: the paired Solo's own flight logs (dataflash logs in /log/dataflash,
# telemetry logs /log/*.tlog*), listed and streamed over the controller's SSH login to the
# Solo (solo_holds). Read only: nothing on the Solo is changed.
SOLO_LIST_PY = r"""
import os, json
out = []
for d in ("/log/dataflash", "/log"):
    try:
        names = os.listdir(d)
    except OSError:
        continue
    for n in names:
        p = os.path.join(d, n)
        if d == "/log" and ".tlog" not in n:
            continue
        if os.path.isfile(p):
            st = os.stat(p)
            out.append([p, st.st_size, int(st.st_mtime)])
print(json.dumps(out))
"""
SOLO_LOG_RE = re.compile(r"^/log/(dataflash/)?[A-Za-z0-9][A-Za-z0-9._-]*$")


def solo_logs():
    """{"files": [{name, size, mtime}]} or {"files": [], "error": text}."""
    try:
        # OpenIPC camera mode points solo.ip at 127.0.0.1 (the loopback NAT): that is the
        # controller itself, not a Solo
        if solo_holds.solo_ip().startswith("127."):
            raise solo_holds.SoloError("no Solo in OpenIPC camera mode")
        rows = json.loads(solo_holds.run("python -", SOLO_LIST_PY))
    except (solo_holds.SoloError, ValueError), e:
        return {"files": [], "error": str(e)}
    files = []
    for p, size, mtime in rows:
        if SOLO_LOG_RE.match(p):
            files.append({"name": p[len("/log/"):], "size": size, "mtime": mtime})
    files.sort(key=lambda x: x["mtime"], reverse=True)
    return {"files": files}


# ------------------------------------------------------------------ HTTP

class Handler(BaseHTTPServer.BaseHTTPRequestHandler):
    server_version = "solo-openipc/1"

    def log_message(self, fmt, *args):
        log("%s %s" % (self.client_address[0], fmt % args))

    def allowed(self):
        local = self.connection.getsockname()[0]
        ok_ips = (read_conf().get("SETTINGS_IP", "10.1.1.1"), "127.0.0.1")
        if local not in ok_ips:
            self.send_error(403)
            return False
        return True

    def pin_ok(self):
        pin = read_conf().get("SETTINGS_PIN", "")
        if not pin:
            return True
        given = self.headers.getheader("X-PIN") or ""
        if not given:
            # plain download links can't send X-PIN: the page also keeps it in a cookie
            m = re.search(r"(?:^|;\s*)solong_pin=([^;]*)", self.headers.getheader("Cookie") or "")
            given = urllib.unquote(m.group(1)) if m else ""
        if same(given, pin):
            return True
        self.reply(401, {"error": "PIN required"})
        return False

    def reply(self, code, obj, ctype="application/json", extra=None):
        body = obj if ctype != "application/json" else json.dumps(obj)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self, limit=65536):
        n = int(self.headers.getheader("Content-Length") or 0)
        if n > limit:
            raise Bad("request too large")
        return self.rfile.read(n)

    def do_GET(self):
        if not self.allowed():
            return
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html", "/controller"):
            page = open(os.path.join(HERE, "index.html"), "rb").read()
            self.reply(200, page, "text/html; charset=utf-8")
        elif path == "/api/status":
            if self.pin_ok():
                self.reply(200, status())
        elif path == "/api/settings":
            if self.pin_ok():
                self.reply(200, settings_view(read_conf()))
        elif path == "/api/calib":
            if self.pin_ok():
                self.reply(200, calib_query())
        elif path == "/api/cameras":
            if self.pin_ok():
                cams, act = cam.cameras()
                self.reply(200, {"cameras": cams, "active": act})
        elif path == "/api/solo_buttons":
            # stock mode: A / B click (shotmanager) and short / long hold (extSettings.conf)
            if self.pin_ok():
                vals, err = solo_holds.get_all()
                self.reply(200, {"values": vals, "error": err,
                                 "options": [[v, n] for v, n in solo_holds.SOLO_BTN_OPTS],
                                 "hold_options": [[v, n] for v, n in solo_holds.SOLO_HOLD_OPTS]})
        elif path == "/api/drone":
            if self.pin_ok():
                self.reply(200, drone_pkg.status())
        elif path == "/api/dvr":
            if self.pin_ok():
                self.reply(200, dvr_list())
        elif path == "/api/tlog":
            if self.pin_ok():
                self.reply(200, tlog_list())
        elif path == "/api/stocktlog":
            if self.pin_ok():
                self.reply(200, stock_tlog_list())
        elif path.startswith("/api/stocktlog/file/"):
            if not self.pin_ok():
                return
            name = urllib.unquote(path[len("/api/stocktlog/file/"):])
            p = os.path.join("/log", name)
            if not STOCK_TLOG_RE.match(name) or not os.path.isfile(p):
                self.reply(404, {"error": "file not found"})
                return
            n = STOCK_TLOG_RE.match(name).group(1)       # "solo.tlog.3" -> "controller-solo-3.tlog"
            self.send_file(p, "application/octet-stream",
                           "controller-solo%s.tlog" % (n.replace(".", "-") if n else ""))
        elif path == "/api/solo/logs":
            if self.pin_ok():
                self.reply(200, solo_logs())
        elif path.startswith("/api/solo/file/"):
            if self.pin_ok():
                self.solo_file(urllib.unquote(path[len("/api/solo/file/"):]))
        elif path.startswith("/api/dvr/file/") or path.startswith("/api/tlog/file/"):
            if not self.pin_ok():
                return
            is_tlog = path.startswith("/api/tlog/file/")
            prefix = "/api/tlog/file/" if is_tlog else "/api/dvr/file/"
            ext = ".tlog" if is_tlog else ".ts"
            ddir = tlog_dir() if is_tlog else dvr_dir()
            ctype = "application/octet-stream" if is_tlog else "video/mp2t"
            name = os.path.basename(path[len(prefix):])
            p = os.path.join(ddir, name)
            if not name.endswith(ext) or not os.path.isfile(p):
                self.reply(404, {"error": "file not found"})
                return
            self.send_file(p, ctype, name)
        elif path in ("/api/keys/gs.key", "/api/keys/drone.key"):
            if not self.pin_ok():
                return
            p = os.path.join(KEYDIR, path.rsplit("/", 1)[1])
            if not os.path.isfile(p):
                self.reply(404, {"error": "no such key on the controller"})
                return
            self.reply(200, open(p, "rb").read(), "application/octet-stream",
                       {"Content-Disposition": "attachment; filename=%s" % os.path.basename(p)})
        else:
            self.send_error(404)

    def send_file(self, p, ctype, fname):
        """Send a local file as a download, 64 KB at a time (the controller is short of RAM)."""
        sz = os.path.getsize(p)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(sz))
        self.send_header("Content-Disposition", "attachment; filename=%s" % fname)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        left = sz        # a file still being written may grow: send what was announced
        with open(p, "rb") as fp:
            while left > 0:
                chunk = fp.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def solo_file(self, name):
        """Stream one of solo_logs() from the Solo in 64 KB pieces."""
        listing = solo_logs()
        if listing.get("error"):
            self.reply(502, {"error": "Solo: " + listing["error"]})
            return
        f = [x for x in listing["files"] if x["name"] == name]
        if not f:        # only names the Solo just listed, so no path tricks
            self.reply(404, {"error": "file not found"})
            return
        size = f[0]["size"]
        fname = "solo-" + os.path.basename(name)
        if name.startswith("dataflash/") and not fname.lower().endswith(".bin"):
            fname += ".bin"      # dataflash.log is a .bin log: Mission Planner opens it by name
        try:
            p = solo_holds.popen("cat '/log/%s'" % name)
        except solo_holds.SoloError, e:
            self.reply(502, {"error": "Solo: %s" % e})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition",
                             "attachment; filename=%s" % fname)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            left = size      # a log still being written may grow: send the listed size
            while left > 0:
                chunk = p.stdout.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)
            if left:
                log("solo log %s: %d bytes short" % (name, left))
        except socket.error:
            log("solo log %s: client went away" % name)
        finally:
            try:
                p.kill()
            except OSError:
                pass
            p.stdout.close()
            p.wait()

    def do_POST(self):
        if not self.allowed() or not self.pin_ok():
            return
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/settings":
                changes = validate(json.loads(self.body()))
                write_conf(changes)
                log("saved %s" % ", ".join(sorted(changes)))
                self.reply(200, {"ok": True, "saved": sorted(changes)})
            elif path == "/api/cameras":
                # More than one camera (Jon, 2026-12-15): choose / add / remove / rename.
                # choose and add change the link (LINK_ID, channel, width) to that camera's.
                d = json.loads(self.body())
                act = d.get("action")
                try:
                    if act == "choose":
                        vals = cam.choose(int(d.get("index", -1)))
                    elif act == "add":
                        vals = cam.add(d.get("name", ""), d.get("link_id"))
                    elif act == "remove":
                        cam.remove(int(d.get("index", -1)))
                        vals = None
                    elif act == "rename":
                        cam.rename(int(d.get("index", -1)), d.get("name", ""))
                        vals = None
                    else:
                        raise Bad("unknown action")
                except cam.Bad as e:
                    raise Bad(str(e))
                if vals:
                    write_conf(validate(vals))
                    run_bg(["sh", BASE + "/settings-mode.sh", "relink"])   # only while video runs
                cams, a = cam.cameras()
                log("cameras: %s -> camera %d of %d" % (act, a + 1, len(cams)))
                self.reply(200, {"ok": True, "cameras": cams, "active": a})
            elif path == "/api/vehicle":
                # Save VEHICLE (applies at boot); with "now", also switch this session:
                # stock -> camera mode, or camera mode -> stock (never while armed).
                d = json.loads(self.body() or "{}")
                want = choice(d.get("vehicle"), VEHICLES, "vehicle")
                cfg = read_conf()
                if cfg.get("VEHICLE", "solo") != want:
                    write_conf({"VEHICLE": want})
                    log("vehicle %s" % want)
                res = {"ok": True, "vehicle": want, "switch": ""}
                if d.get("now"):
                    in_ng = os.path.exists(NG_FLAG)
                    in_cam = os.path.exists(CAMERA_FLAG)
                    cam_ch = cfg.get("CAMERA_CHANNEL", cfg.get("CHANNEL", "161"))
                    if want == "ask":
                        res["switch"] = "the controller asks at the next power-on"
                    elif want == "camera" and not in_ng:
                        if not card_can_tune(cam_ch):
                            self.reply(409, {"error": "saved, but the Wi-Fi card can't use channel %s "
                                             "(the 5.8 GHz card is needed)" % cam_ch})
                            return
                        run_bg(["sh", BASE + "/solo-ng-mode.sh", "camera"])
                        res["switch"] = "switching to camera mode"
                    elif want == "solo" and in_cam:
                        if vehicle_armed():
                            self.reply(409, {"error": ARMED_MSG})
                            return
                        run_bg(["sh", BASE + "/solo-ng-mode.sh", "stock"])
                        res["switch"] = "switching to Solo (stock) mode"
                    else:
                        res["switch"] = "already in that mode"
                    log("vehicle switch: %s" % res["switch"])
                self.reply(200, res)
            elif path == "/api/calib":
                # ArduPilot calibration (bin/calib.py via menu.py). It refuses while armed itself.
                action = choice(json.loads(self.body() or "{}").get("action"), CAL_ACTIONS, "action")
                if action not in ("next", "cancel") and vehicle_armed():
                    self.reply(409, {"error": "vehicle is armed: disarm first"})
                    return
                r = calib_query(action)
                self.reply(200 if r.get("ok") else 409, r)
            elif path in ("/api/dvr/delete", "/api/tlog/delete"):
                d = json.loads(self.body() or "{}")
                name = str(d.get("name") or "")
                is_tlog = path == "/api/tlog/delete"
                ddir = tlog_dir() if is_tlog else dvr_dir()
                ext = ".tlog" if is_tlog else ".ts"
                if name == "*":
                    n = 0
                    if os.path.isdir(ddir):
                        for fn in os.listdir(ddir):
                            if fn.endswith(ext):
                                os.unlink(os.path.join(ddir, fn))
                                n += 1
                    self.reply(200, {"ok": True, "deleted": n})
                else:
                    fn = os.path.basename(name)
                    p = os.path.join(ddir, fn)
                    if not fn.endswith(ext) or not os.path.isfile(p):
                        self.reply(404, {"error": "file not found"})
                        return
                    os.unlink(p)
                    self.reply(200, {"ok": True, "deleted": 1})
            elif path == "/api/solo_buttons":
                d = json.loads(self.body() or "{}")
                if not isinstance(d, dict) or not d:
                    raise Bad("nothing to save")
                try:
                    vals, err = solo_holds.set_all(dict((str(k), str(v)) for k, v in d.items()))
                except (ValueError, solo_holds.SoloError, socket.error, struct.error), e:
                    raise Bad("not saved: %s" % e)
                log("Solo buttons saved: %s" % ", ".join(sorted(d)))
                self.reply(200, {"ok": True, "values": vals, "error": err})
            elif path == "/api/drone":
                # on its own (bin/drone_pkg.py): it checks the Solo, works and reports in GET /api/drone
                d = json.loads(self.body() or "{}")
                act = choice(d.get("action"), ("install", "remove", "opensolo"), "action")
                more = [choice(d.get("cube"), drone_pkg.CUBES, "cube")] if act == "opensolo" else []
                if drone_pkg.state().get("busy"):
                    self.reply(409, {"error": "already running"})
                    return
                drone_pkg.tell(act, drone_pkg.STARTING)
                run_bg(["python", BASE + "/bin/drone_pkg.py", act] + more)
                log("drone package: %s" % act)
                self.reply(200, {"ok": True})
            elif path == "/api/apply":
                # restart the bridge with the saved RC / screen settings
                if vehicle_armed():
                    self.reply(409, {"error": ARMED_MSG})
                    return
                run_bg(["sh", BASE + "/settings-mode.sh", "apply"])
                self.reply(200, {"ok": True})
            elif path == "/api/mode":
                want = json.loads(self.body()).get("mode")
                if want not in ("settings", "video"):
                    raise Bad("mode must be settings or video")
                if want == "video" and not os.path.exists(NG_FLAG) and not os.path.exists(SETTINGS_FLAG):
                    # Solo (stock) mode: video alone would drop this Wi-Fi without
                    # moving anything over; camera mode is the Vehicle choice (or A + B).
                    raise Bad("in Solo mode: choose OpenIPC 5 GHz under Vehicle to switch")
                if want == "settings" and vehicle_armed():
                    self.reply(409, {"error": ARMED_MSG})
                    return
                run_bg(["sh", BASE + "/settings-mode.sh", "on" if want == "settings" else "off"])
                self.reply(200, {"ok": True})
            elif path == "/api/camera/fw":
                n = int(self.headers.get("Content-Length", "0"))
                if n <= 0 or n > 24 * 1024 * 1024:
                    raise Bad("firmware archive must be 1 B to 24 MB (got %d)" % n)
                # "name (1).tgz" is what browsers make of a second download
                name = re.sub(r" ?\(\d+\)(?=\.tgz$)", "", os.path.basename(self.headers.get("X-File-Name", "")))
                if not camera_fw.chip_of(name):
                    raise Bad("the file name says which camera it is for: expected openipc.ssc30kq-nor-wfbng.tgz, "
                              "openipc.ssc338q-nor-wfbng.tgz or a board build like ssc338q_wfbng_runcam-wifilink-nor.tgz")
                if not os.path.isdir(camera_fw.DIR):
                    os.makedirs(camera_fw.DIR)
                tmp = os.path.join(camera_fw.DIR, "upload.tmp")
                try:
                    f = open(tmp, "wb")
                    left = n
                    try:
                        while left > 0:
                            chunk = self.rfile.read(min(65536, left))
                            if not chunk:
                                raise Bad("upload ended early")
                            f.write(chunk)
                            left -= len(chunk)
                    finally:
                        f.close()
                    try:
                        camera_fw.unpack(tmp, name)
                    except camera_fw.BadFirmware, e:
                        raise Bad(str(e))
                    os.rename(tmp, os.path.join(camera_fw.DIR, name))
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                log("staged camera firmware %s (%d bytes)" % (name, n))
                self.reply(200, {"ok": True, "camera_fw": camera_fw_info()})
            elif path == "/api/camera/flash":
                if vehicle_armed():
                    self.reply(409, {"error": ARMED_MSG})
                    return
                if not camera_fw.staged():
                    self.reply(400, {"error": "no camera firmware on the controller: upload it first"})
                    return
                cfg = read_conf()
                cam_ch = cfg.get("CAMERA_CHANNEL", cfg.get("CHANNEL", "161"))
                if not card_can_tune(cam_ch):
                    self.reply(409, {"error": "the Wi-Fi card can't use channel %s (the 5.8 GHz card is needed)" % cam_ch})
                    return
                open(CAMERA_FLASH_FLAG, "w").close()
                if os.path.exists(CAMERA_FLAG):
                    run_bg(["python", BASE + "/bin/camera_flash.py"])
                    msg = "flashing camera over 5.8 GHz link"
                else:
                    run_bg(["sh", BASE + "/solo-ng-mode.sh", "camera"])
                    msg = "switching to camera mode to flash firmware"
                log("camera flash queued: %s" % msg)
                self.reply(200, {"ok": True, "message": msg})
            elif path == "/api/keys/generate":
                old = stash_keys()
                kg = subprocess.Popen([BASE + "/bin/wfb_keygen"], cwd=KEYDIR,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                out = kg.communicate()[0]
                if kg.returncode != 0:
                    raise Bad("wfb_keygen failed: %s" % out.strip())
                log("new key pair, old keys in %s" % old)
                self.reply(200, {"ok": True, "old": old, "keys": key_info()})
            elif path in ("/api/keys/gs.key", "/api/keys/drone.key"):
                data = self.body(1024)
                if len(data) != 64:
                    raise Bad("a wfb-ng key file is exactly 64 bytes (got %d)" % len(data))
                old = stash_keys()
                name = path.rsplit("/", 1)[1]
                p = os.path.join(KEYDIR, name)
                f = open(p + ".tmp", "wb")
                f.write(data)
                f.close()
                os.chmod(p + ".tmp", 0600)
                os.rename(p + ".tmp", p)
                if name == "gs.key":
                    # Our drone.key belonged to the old gs.key (a copy is in old/):
                    # don't offer it any more.
                    try:
                        os.remove(os.path.join(KEYDIR, "drone.key"))
                    except OSError:
                        pass
                log("uploaded %s, old keys in %s" % (name, old))
                self.reply(200, {"ok": True, "old": old, "keys": key_info()})
            else:
                self.send_error(404)
        except Bad, e:
            self.reply(400, {"error": str(e)})
        except ValueError, e:
            self.reply(400, {"error": "bad request: %s" % e})


class Server(SocketServer.ThreadingMixIn, BaseHTTPServer.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    # SETTINGS_PORT (8080). Port 80 belongs to bin/web_front (Solo Web Utility; it sends
    # /controller, and everything in OpenIPC mode, here). Without it: port 80 too.
    import threading
    ports = []
    front = read_conf().get("WEB_FRONT", "0") == "1" and os.access(WEB_FRONT, os.X_OK)
    for p in (() if front else (80,)) + (int(read_conf().get("SETTINGS_PORT", PORT)),):
        if p in ports:
            continue
        try:
            srv = Server(("0.0.0.0", p), Handler)
        except socket.error, e:
            log("port %d: %s" % (p, e))
            continue
        ports.append(p)
        t = threading.Thread(target=srv.serve_forever)
        t.daemon = True
        t.start()
    if not ports:
        sys.exit(1)
    log("settings server on port %s" % ", ".join(str(p) for p in ports))
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
