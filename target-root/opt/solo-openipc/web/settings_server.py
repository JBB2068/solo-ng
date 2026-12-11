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
# In Solo (stock) mode the page also reaches the paired Solo's bin/air_ctl.py over
# the SoloLink Wi-Fi: it shows the Solo's settings and temperature, and copies the
# channel, bandwidth, link_id and drone.key to it (Solo-only video settings too),
# so the next A + B switch finds a matching link. See docs/solo-ng-switch.md.
# Every value is checked against a whitelist before it is written. Changes take
# effect by restarting the Solo-NG scripts, never stock services.
#
# Trust boundary: the SoloLink AP's WPA2 password, plus SETTINGS_PIN in
# openipc.conf if set (sent by the page as the X-PIN header). Requests are only
# answered on SETTINGS_IP (the AP address) and 127.0.0.1.

import BaseHTTPServer
import SocketServer
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import time

BASE = "/opt/solo-openipc"
CONF = BASE + "/etc/openipc.conf"
KEYDIR = BASE + "/keys"
HERE = os.path.dirname(os.path.abspath(__file__))
RC_STATUS = "/var/run/solo-openipc-rc.status"
SETTINGS_FLAG = "/var/run/solo-openipc-settings"
NG_FLAG = "/var/run/solo-openipc-ng"         # solo-ng-mode.sh: exists in Solo-NG mode
VIDEO_RUN = "/var/run/solo-openipc-video.run"
CAMERA_FLAG = "/var/run/solo-openipc-camera"  # Solo-NG with an OpenIPC camera, no Solo
CAMERA_FW = "/log/solo-openipc/camera-fw/openipc.ssc30kq-nor-wfbng.tgz"
CAMERA_FLASH_FLAG = "/var/run/solo-openipc-flash-camera"
# VEHICLE in openipc.conf (docs/vehicle-choice.md): how the controller starts at power-on.
#   solo = Stock SoloLink, solo_ng = WFB-NG 2.4 GHz with the Solo, camera = OpenIPC 5 GHz,
#   ask = choose on the controller screen (bin/boot_ask.py)
VEHICLES = ["solo", "solo_ng", "camera", "ask"]
PORT = 8080

# 2.4 GHz for the stock cards (both sides on the same channel), 5 GHz for the WLE200NX.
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
MODE_VALUES = [""] + COPTER_MODES + ["slot%d" % i for i in range(1, 7)]
PLANE_MODE_VALUES = [""] + PLANE_MODES + ["slot%d" % i for i in range(1, 7)]
# HDMI OSD look. OSD_STYLE panels = bin/hdmi_osd (SoloWebUtility2's overlay),
# classic = bin/osd.py; both re-read openipc.conf within 2 s ("" = from OSD_UNITS).
# OSD and OSD_STYLE take effect at the next Solo-NG start.
OSD_CHOICES = {
    "OSD": ["0", "1"],
    "DVR_AUTO_ARM": ["0", "1"],
    "OSD_STYLE": ["panels", "classic"],
    "OSD_UNITS": ["metric", "imperial"],
    "OSD_DIST_UNIT": ["", "m", "ft"],
    "OSD_SPEED_UNIT": ["", "kmh", "ms", "mph", "kn"],
    "OSD_TEMP_UNIT": ["", "c", "f"],
    "OSD_TEXT_SIZE": ["s", "m", "l"],
    "OSD_BG": ["none", "dark", "grey", "blue"],
}
TEXT_RE = re.compile(r"^[A-Za-z0-9 .:_+-]{0,20}$")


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
        elif k == "RC_RATE_HZ":
            out[k] = str(as_int(v, 20, 50, k))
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
        elif k == "BOOT_VIDEO":
            out[k] = choice(v, ["0", "1", "auto"], k)
        elif k == "VEHICLE":
            out[k] = choice(v, VEHICLES, k)
        elif k == "FEC_ADAPT":
            out[k] = choice(v, ["0", "1"], k)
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
        "RC_RATE_HZ": cfg.get("RC_RATE_HZ", "50"),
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
        "BOOT_VIDEO": cfg.get("BOOT_VIDEO", "0"),
        "VEHICLE": cfg.get("VEHICLE", "solo"),
        "CAMERA_CHANNEL": cfg.get("CAMERA_CHANNEL", "161"),
        "OSD": cfg.get("OSD", "1"),
        "OSD_STYLE": cfg.get("OSD_STYLE", "panels"),
        "OSD_OPACITY": cfg.get("OSD_OPACITY", "65"),
        "OSD_UNITS": cfg.get("OSD_UNITS", "metric"),
        "OSD_DIST_UNIT": cfg.get("OSD_DIST_UNIT", ""),
        "OSD_SPEED_UNIT": cfg.get("OSD_SPEED_UNIT", ""),
        "OSD_TEMP_UNIT": cfg.get("OSD_TEMP_UNIT", ""),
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
        "vehicle": cfg.get("VEHICLE", "solo"),
        "boot_mode": cfg.get("BOOT_MODE", "ng"),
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
    }


def camera_fw_info():
    if not os.path.isfile(CAMERA_FW):
        return {"staged": False}
    st = os.stat(CAMERA_FW)
    return {
        "staged": True,
        "name": os.path.basename(CAMERA_FW),
        "size": st.st_size,
        "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
    }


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


# ------------------------------------------------------------------ the Solo (air side)
#
# In stock mode the paired Solo is on the SoloLink Wi-Fi, and its bin/air_ctl.py
# answers UDP SOLO_CTL_PORT from 10.1.1.1 only. These settings must be the same on
# both sides, or the next A + B switch finds no link:
LINK_KEYS = ["CHANNEL", "BANDWIDTH", "LINK_ID"]
# Solo-only settings the page can change (checked again on the Solo):
SOLO_KEYS = {
    "INJECT_RATE": lambda v: "" if str(v) == "" else choice(v, ["6", "9", "12", "18", "24", "36", "48", "54"], "Solo injection rate"),
    "TXPOWER_MBM": lambda v: "" if str(v) == "" else str(as_int(v, 0, 3000, "Solo TX power")),
    "VIDEO": lambda v: choice(v, ["0", "1"], "Solo video"),
    "VIDEO_BITRATE": lambda v: str(as_int(v, 500000, 12000000, "Solo video bitrate")),
    "VIDEO_GOP": lambda v: str(as_int(v, 5, 120, "Solo keyframe interval")),
    "VIDEO_FEC_K": lambda v: str(as_int(v, 1, 32, "Solo video FEC k")),
    "VIDEO_FEC_N": lambda v: str(as_int(v, 1, 32, "Solo video FEC n")),
}


# Latency <-> range slider (Solo air side, stock 2.4 GHz cards). One step sets the
# Solo's injection rate, video bitrate, starting FEC and wfb_tx input buffer, and
# the controller's adaptive FEC range (rc_bridge.py FEC_LEVELS / FEC_START, whose
# start must equal the Solo's k/n). The RC/telemetry uplink is not touched: it
# always stays on its most robust settings. Bench 2026-12-04 (docs/video-latency.md):
# step 3 measured 190-260 ms glass to glass with a solid picture.
LINK_PROFILES = [
    ("Lowest latency", "36", 3000000, "8/9 8/10 8/12", "8/10", 262144),
    ("Low latency", "24", 3000000, "8/9 8/10 8/12 8/14", "8/10", 524288),
    ("Balanced", "24", 2500000, "8/9 8/10 8/12 8/14", "8/12", 1048576),
    ("Long range", "12", 2000000, "8/10 8/12 8/14 8/16", "8/12", 1048576),
    ("Longest range", "6", 1200000, "8/12 8/14 8/16", "8/14", 1048576),
]
PROFILE_SOLO_KEYS = ["INJECT_RATE", "VIDEO_BITRATE", "VIDEO_FEC_K", "VIDEO_FEC_N", "VIDEO_TX_RCVBUF"]


def link_profile(i):
    """(name, controller changes, Solo changes) for step i (1-based)."""
    name, rate, br, levels, start, rcvbuf = LINK_PROFILES[i - 1]
    k, n = start.split("/")
    ctrl = {"LINK_PROFILE": str(i), "FEC_LEVELS": levels, "FEC_START": start}
    solo = {"INJECT_RATE": rate, "VIDEO_BITRATE": str(br), "VIDEO_FEC_K": k, "VIDEO_FEC_N": n,
            "VIDEO_TX_RCVBUF": str(rcvbuf)}
    return name, ctrl, solo


def link_profiles_view():
    cur = read_conf().get("LINK_PROFILE", "")
    steps = []
    for i in range(1, len(LINK_PROFILES) + 1):
        name, ctrl, solo = link_profile(i)
        steps.append({"step": i, "name": name, "inject_mbps": solo["INJECT_RATE"],
                      "bitrate_kbps": int(solo["VIDEO_BITRATE"]) // 1000,
                      "fec_levels": ctrl["FEC_LEVELS"], "fec_start": ctrl["FEC_START"],
                      "buffer_kb": int(solo["VIDEO_TX_RCVBUF"]) // 1024})
    return {"current": int(cur) if cur.isdigit() else None, "steps": steps}


def solo_ip():
    try:
        ip = open("/var/run/solo.ip").read().strip()
    except IOError:
        return None
    return ip if ip and ip != "127.0.0.1" else None


def solo_ask(msg, tries=3, timeout=1.0):
    """Send one request to the Solo's air_ctl.py; returns the answer after "SOLO-NG " or None."""
    ip = solo_ip()
    if not ip or os.path.exists(VIDEO_RUN):
        return None
    port = int(read_conf().get("SOLO_CTL_PORT", "5710") or 5710)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        for i in range(tries):
            try:
                s.sendto(msg, (ip, port))
                while True:
                    d, a = s.recvfrom(4096)
                    if a[0] == ip and d.startswith("SOLO-NG "):
                        return d[8:]
            except socket.timeout:
                continue
            except socket.error:
                return None
    finally:
        s.close()
    return None


def drone_key():
    p = os.path.join(KEYDIR, "drone.key")
    try:
        return open(p, "rb").read()
    except IOError:
        return None


def solo_view():
    """The Solo's settings and whether its link settings match ours."""
    ans = solo_ask("SOLO-NG get")
    if not ans or not ans.startswith("conf "):
        why = "no Solo paired" if not solo_ip() else (
            "only reachable in Solo (stock) mode" if os.path.exists(VIDEO_RUN) else "not answering")
        return {"reachable": False, "why": why}
    try:
        s = json.loads(ans[5:])
    except ValueError:
        return {"reachable": False, "why": "bad answer"}
    cfg = read_conf()
    conf = s.get("conf", {})
    match = dict((k, str(conf.get(k, "")) == cfg.get(k, "")) for k in LINK_KEYS)
    dk = drone_key()
    match["KEY"] = (hashlib.md5(dk).hexdigest() == s.get("key_md5")) if dk else None
    s.update({"reachable": True, "match": match,
              "in_sync": all(match[k] for k in LINK_KEYS) and match["KEY"] is not False})
    return s


def solo_push(extra=None, key=True):
    """Copy our link settings (plus extra Solo-only ones) and drone.key to the Solo.
    Returns (ok, text)."""
    cfg = read_conf()
    changes = dict((k, cfg.get(k, "")) for k in LINK_KEYS)
    changes.update(extra or {})
    ans = solo_ask("SOLO-NG set " + json.dumps(changes))
    if ans is None:
        return False, "Solo not reachable (it is only reachable in Solo mode, paired)"
    if ans != "set ok":
        return False, "Solo: " + ans
    dk = drone_key()
    if key and dk:
        ans = solo_ask("SOLO-NG key " + base64.b64encode(dk))
        if ans is None or not ans.startswith("key ok"):
            return False, "Solo settings copied, but drone.key failed: %s" % (ans or "no answer")
        return True, "Solo updated (settings and drone.key)"
    return True, "Solo updated" + ("" if dk else " (no drone.key on the controller to copy)")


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
        if path in ("/", "/index.html"):
            page = open(os.path.join(HERE, "index.html"), "rb").read()
            self.reply(200, page, "text/html; charset=utf-8")
        elif path == "/api/status":
            if self.pin_ok():
                self.reply(200, status())
        elif path == "/api/settings":
            if self.pin_ok():
                self.reply(200, settings_view(read_conf()))
        elif path == "/api/solo":
            if self.pin_ok():
                self.reply(200, solo_view())
        elif path == "/api/link_profile":
            if self.pin_ok():
                self.reply(200, link_profiles_view())
        elif path == "/api/dvr":
            if self.pin_ok():
                self.reply(200, dvr_list())
        elif path == "/api/tlog":
            if self.pin_ok():
                self.reply(200, tlog_list())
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
            sz = os.path.getsize(p)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(sz))
            self.send_header("Content-Disposition", "attachment; filename=%s" % name)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(p, "rb") as fp:
                while True:
                    chunk = fp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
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

    def do_POST(self):
        if not self.allowed() or not self.pin_ok():
            return
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/settings":
                changes = validate(json.loads(self.body()))
                before = read_conf()
                write_conf(changes)
                log("saved %s" % ", ".join(sorted(changes)))
                res = {"ok": True, "saved": sorted(changes)}
                # Link settings changed: copy them to the Solo now, if it is reachable.
                if any(changes.get(k, before.get(k, "")) != before.get(k, "") for k in LINK_KEYS) \
                        and solo_ip():
                    ok, txt = solo_push(key=False)
                    res["solo"] = txt
                    log("solo sync after save: %s" % txt)
                self.reply(200, res)
            elif path == "/api/solo/sync":
                d = json.loads(self.body() or "{}")
                extra = {}
                for k, v in (d.get("settings") or {}).items():
                    k = str(k)
                    if k not in SOLO_KEYS:
                        raise Bad("unknown Solo setting %s" % k)
                    extra[k] = SOLO_KEYS[k](v)
                if "VIDEO_FEC_K" in extra and "VIDEO_FEC_N" in extra \
                        and int(extra["VIDEO_FEC_K"]) > int(extra["VIDEO_FEC_N"]):
                    raise Bad("Solo video FEC: k must not be larger than n")
                ok, txt = solo_push(extra)
                log("solo sync: %s" % txt)
                if ok and any(k in extra for k in PROFILE_SOLO_KEYS):
                    write_conf({"LINK_PROFILE": ""})   # hand-set: the slider shows "custom"
                self.reply(200 if ok else 502, {"ok": ok, "solo": txt} if ok else {"error": txt})
            elif path == "/api/link_profile":
                d = json.loads(self.body() or "{}")
                i = as_int(d.get("profile"), 1, len(LINK_PROFILES), "profile")
                if vehicle_armed():
                    self.reply(409, {"error": ARMED_MSG})
                    return
                name, ctrl, solo = link_profile(i)
                # The Solo first: if it can't take the step, change nothing here, so
                # FEC_START keeps matching the Solo's k/n.
                ok, txt = solo_push(solo, key=False)
                log("link profile %d (%s): %s" % (i, name, txt))
                if not ok:
                    self.reply(502, {"error": txt})
                    return
                write_conf(ctrl)
                self.reply(200, {"ok": True, "profile": i, "name": name, "solo": txt})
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
                    if cfg.get("BOOT_MODE", "ng") != "stock":
                        res["switch"] = "dedicated Solo-NG (BOOT_MODE=ng): applies at the next boot"
                    elif want == "ask":
                        res["switch"] = "the controller asks at the next power-on"
                    elif want == "camera" and not in_ng:
                        if not card_can_tune(cam_ch):
                            self.reply(409, {"error": "saved, but the Wi-Fi card can't use channel %s "
                                             "(the 5.8 GHz card is needed)" % cam_ch})
                            return
                        run_bg(["sh", BASE + "/solo-ng-mode.sh", "camera"])
                        res["switch"] = "switching to camera mode"
                    elif want == "solo_ng" and not in_ng:
                        if not card_can_tune(cfg.get("CHANNEL", "161")):
                            self.reply(409, {"error": "saved, but the Wi-Fi card can't use channel %s"
                                             % cfg.get("CHANNEL", "")})
                            return
                        # the same as A + B: asks the Solo (it must be paired and on)
                        run_bg(["sh", BASE + "/solo-ng-mode.sh", "ng"])
                        res["switch"] = "asking the Solo to switch to WFB-NG 2.4 GHz"
                    elif want == "solo" and in_cam:
                        if vehicle_armed():
                            self.reply(409, {"error": ARMED_MSG})
                            return
                        run_bg(["sh", BASE + "/solo-ng-mode.sh", "stock"])
                        res["switch"] = "switching to Solo (stock) mode"
                    elif want in ("camera", "solo") and in_ng and not in_cam:
                        res["switch"] = "in Solo-NG with a Solo: hold A + B to go back to stock first"
                    elif want == "solo_ng" and in_cam:
                        res["switch"] = "in camera mode: switch to Stock SoloLink first"
                    else:
                        res["switch"] = "already in that mode"
                    log("vehicle switch: %s" % res["switch"])
                self.reply(200, res)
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
                    # moving the Solo over; switching is A + B (solo-ng-mode.sh).
                    raise Bad("in Solo mode: hold A + B for 3 s to switch to Solo-NG")
                if want == "settings" and vehicle_armed():
                    self.reply(409, {"error": ARMED_MSG})
                    return
                run_bg(["sh", BASE + "/settings-mode.sh", "on" if want == "settings" else "off"])
                self.reply(200, {"ok": True})
            elif path == "/api/camera/fw":
                n = int(self.headers.get("Content-Length", "0"))
                if n <= 0 or n > 24 * 1024 * 1024:
                    raise Bad("firmware archive must be 1 B to 24 MB (got %d)" % n)
                fw_dir = os.path.dirname(CAMERA_FW)
                if not os.path.isdir(fw_dir):
                    os.makedirs(fw_dir)
                tmp = CAMERA_FW + ".tmp"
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
                    tf = tarfile.open(tmp, "r:gz")
                    try:
                        names = set(tf.getnames())
                    finally:
                        tf.close()
                    for req in ("uImage.ssc30kq", "rootfs.squashfs.ssc30kq"):
                        if req not in names:
                            raise Bad("archive missing %s (expected openipc.ssc30kq-nor-wfbng.tgz)" % req)
                except (tarfile.TarError, OSError), e:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    raise Bad("invalid .tgz firmware archive: %s" % e)
                os.rename(tmp, CAMERA_FW)
                log("staged camera firmware %s (%d bytes)" % (CAMERA_FW, n))
                self.reply(200, {"ok": True, "camera_fw": camera_fw_info()})
            elif path == "/api/camera/flash":
                if vehicle_armed():
                    self.reply(409, {"error": ARMED_MSG})
                    return
                if not os.path.isfile(CAMERA_FW):
                    self.reply(400, {"error": "no camera firmware staged; upload openipc.ssc30kq-nor-wfbng.tgz first"})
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
                res = {"ok": True, "old": old, "keys": key_info()}
                if solo_ip():
                    ok, txt = solo_push()
                    res["solo"] = txt
                    log("solo sync after new keys: %s" % txt)
                self.reply(200, res)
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
                    # don't offer it or copy it to the Solo any more.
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
    # Port 80 so the page is just http://10.1.1.1/ (nothing else on the controller
    # uses it); SETTINGS_PORT (8080) too, for old bookmarks. Port 80 is optional.
    import threading
    ports = []
    for p in (80, int(read_conf().get("SETTINGS_PORT", PORT))):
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
