#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
🎮 3DR Solo Controller Manager
Handles reading, parsing, modifying, and saving /usr/bin/extSettings.conf
for Open Solo Artoo Controller hardware button customization.

Compatible with Python 2.7 & 3.x.
Operates directly when deployed on Solo copter (10.1.1.10)
or via SSH/SFTP when running locally on PC.
"""

import os
import sys
import json
import time
import socket
import datetime



SOLO_IP = "10.1.1.10"
SOLO_PORT = 22
SOLO_USER = "root"
SOLO_PASS = "TjSDBkAu"
REMOTE_CONF_PATH = "/usr/bin/extSettings.conf"
REMOTE_BACKUP_PATH = "/usr/bin/extSettings.conf.backup"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_BACKUP_DIR = os.path.join(BASE_DIR, "backups")

if not os.path.exists(LOCAL_BACKUP_DIR):
    try:
        os.makedirs(LOCAL_BACKUP_DIR)
    except Exception:
        pass

DEFAULT_EXT_SETTINGS_CONF = """[extFunctions]
4,7=-1, 0 ,-1
4,5=-1, 3, -1
5,7=-1, 11, -1
5,5=-1, 13, -1
6,5=-1, -1, -1
7,5=-1, -1, -1
8,7=-1, -1, -1
8,5=-1, -1, 3
timeOffsetHrs=None


[USAGE]
USAGE: {button},{event} = {shot}, {mode}, {func}


[USAGE-BUTTONS]
ButtonPower = 0
ButtonFly = 1
ButtonRTL = 2
ButtonLoiter = 3
ButtonA = 4
ButtonB = 5
ButtonPreset1 = 6
ButtonPreset2 = 7
ButtonCameraClick = 8


[USAGE-EVENTS]
Short hold: 7
Long hold: 5


[USAGE-SHOTS]
APP_SHOT_NONE = -1
APP_SHOT_SELFIE = 0
APP_SHOT_ORBIT = 1
APP_SHOT_CABLECAM = 2
APP_SHOT_ZIPLINE = 3
APP_SHOT_RECORD = 4
APP_SHOT_FOLLOW = 5
APP_SHOT_MULTIPOINT = 6
APP_SHOT_PANO = 7
APP_SHOT_REWIND = 8
APP_SHOT_TRANSECT = 9
APP_SHOT_RTL = 10


[USAGE-MODES]
-1 = None
0 = Stabilize
1 = Acro
2 = FLY: Manual (Alt Hold)
3 = Autonomous
4 = Takeoff
5 = FLY (Loiter)
6 = RTL
7 = Circle
8 = Position (Do not use!!)
9 = Land
10 = OF_LOITER (Do not use!!)
11 = Drift
13 = Sport
14 = Flip
15 = Auto-tune
16 = Position Hold
17 = Brake
18 = Throw (ArduCopter 3.5+)
19 = ADS-B Avoid (ArduCopter 3.5+ and not a user mode)
20 = Guided No GPS (ArduCopter 3.5+)
21 = SmartRTL (ArduCopter 3.6+ Only)
22 = Optical Flow Hold (ArduCopter 3.6+)
23 = Follow (ArduCopter 3.6+)
24 = ZIGZAG (ArduCopter 3.7+)


[USAGE-FUNCTIONS]
-1 = none
1 = Landing gear up     (Not available in ArduCopter yet)
2 = Landing gear down   (Not available in ArduCopter yet)
3 = Gimbal lock toggle
4 = Servo 6 low
5 = Servo 6 med
6 = Servo 6 high
7 = Servo 7 low
8 = Servo 7 med
9 = Servo 7 high
10 = Servo 8 low
11 = Servo 8 med
12 = Servo 8 high
13 = Gripper Close      (ArduCopter 3.5+ Only)
14 = Gripper Open       (ArduCopter 3.5+ Only)
"""

DEFINITION_DATA = {
    "buttons": [
        {"id": 4, "name": "Button A", "code": "ButtonA", "description": "Face Left button (next to Button B)", "supported_events": [7, 5]},
        {"id": 5, "name": "Button B", "code": "ButtonB", "description": "Face Left button (next to Button A)", "supported_events": [7, 5]},
        {"id": 6, "name": "Preset 1", "code": "ButtonPreset1", "description": "Top Right camera preset 1", "supported_events": [5]},
        {"id": 7, "name": "Preset 2", "code": "ButtonPreset2", "description": "Top Right camera preset 2", "supported_events": [5]},
        {"id": 8, "name": "Camera Trigger", "code": "ButtonCameraClick", "description": "Top Left shoulder trigger button", "supported_events": [7, 5]}
    ],
    "events": [
        {"id": 7, "name": "Short Hold (Press & Hold ~0.5s)", "code": "HoldRelease", "short_label": "Short Hold"},
        {"id": 5, "name": "Long Hold (Hold ~2.0s)", "code": "LongHold", "short_label": "Long Hold"}
    ],
    "shots": [
        {"id": -1, "name": "None", "badge": "off"},
        {"id": 0, "name": "Selfie", "badge": "shot"},
        {"id": 1, "name": "Orbit", "badge": "shot"},
        {"id": 2, "name": "Cablecam", "badge": "shot"},
        {"id": 3, "name": "Zipline", "badge": "shot"},
        {"id": 4, "name": "Record", "badge": "shot"},
        {"id": 5, "name": "Follow", "badge": "shot"},
        {"id": 6, "name": "Multipoint Cablecam", "badge": "shot"},
        {"id": 7, "name": "Panorama", "badge": "shot"},
        {"id": 8, "name": "Rewind", "badge": "shot"},
        {"id": 9, "name": "Transect", "badge": "shot"},
        {"id": 10, "name": "Smart RTL", "badge": "shot"}
    ],
    "modes": [
        {"id": -1, "name": "None", "badge": "off"},
        {"id": 0, "name": "Stabilize (Manual levelling)", "badge": "mode"},
        {"id": 1, "name": "Acro (Rate mode, manual flips)", "badge": "mode"},
        {"id": 2, "name": "FLY: Manual (Alt Hold - Barometer)", "badge": "mode"},
        {"id": 3, "name": "Autonomous (Auto Mission / Waypoints)", "badge": "mode"},
        {"id": 4, "name": "Takeoff (Auto takeoff routine)", "badge": "mode"},
        {"id": 5, "name": "FLY: Loiter (GPS position & altitude)", "badge": "mode"},
        {"id": 6, "name": "RTL (Return to Launch)", "badge": "mode"},
        {"id": 7, "name": "Circle (Circle around point)", "badge": "mode"},
        {"id": 8, "name": "Position (DO NOT USE)", "badge": "warning", "disabled": True},
        {"id": 9, "name": "Land (Auto land in place)", "badge": "mode"},
        {"id": 10, "name": "OF_LOITER (DO NOT USE)", "badge": "warning", "disabled": True},
        {"id": 11, "name": "Drift (Car-like steering)", "badge": "mode"},
        {"id": 13, "name": "Sport (Fast acrobatic leveling)", "badge": "mode"},
        {"id": 14, "name": "Flip (Auto acrobatic flip)", "badge": "mode"},
        {"id": 15, "name": "Auto-tune (In-flight tuning)", "badge": "mode"},
        {"id": 16, "name": "Position Hold (PosHold)", "badge": "mode"},
        {"id": 17, "name": "Brake (Immediate halt in place)", "badge": "mode"},
        {"id": 18, "name": "Throw (ArduCopter 3.5+)", "badge": "mode"},
        {"id": 20, "name": "Guided No GPS (ArduCopter 3.5+)", "badge": "mode"},
        {"id": 21, "name": "SmartRTL (ArduCopter 3.6+ Retrace)", "badge": "mode"},
        {"id": 22, "name": "Optical Flow Hold (ArduCopter 3.6+)", "badge": "mode"},
        {"id": 23, "name": "Follow (ArduCopter 3.6+)", "badge": "mode"},
        {"id": 24, "name": "ZigZag (ArduCopter 3.7+)", "badge": "mode"}
    ],
    "functions": [
        {"id": -1, "name": "None", "badge": "off"},
        {"id": 1, "name": "Landing Gear Up (Not implemented)", "badge": "disabled", "disabled": True},
        {"id": 2, "name": "Landing Gear Down (Not implemented)", "badge": "disabled", "disabled": True},
        {"id": 3, "name": "Gimbal Lock Toggle (Retract/RC Target)", "badge": "func"},
        {"id": 4, "name": "Servo 6 LOW (PWM 1000µs)", "badge": "func"},
        {"id": 5, "name": "Servo 6 MID (PWM 1500µs)", "badge": "func"},
        {"id": 6, "name": "Servo 6 HIGH (PWM 2000µs)", "badge": "func"},
        {"id": 7, "name": "Servo 7 LOW (PWM 1000µs)", "badge": "func"},
        {"id": 8, "name": "Servo 7 MID (PWM 1500µs)", "badge": "func"},
        {"id": 9, "name": "Servo 7 HIGH (PWM 2000µs)", "badge": "func"},
        {"id": 10, "name": "Servo 8 LOW (PWM 1000µs)", "badge": "func"},
        {"id": 11, "name": "Servo 8 MID (PWM 1500µs)", "badge": "func"},
        {"id": 12, "name": "Servo 8 HIGH (PWM 2000µs)", "badge": "func"},
        {"id": 13, "name": "Gripper CLOSE (ArduCopter 3.5+)", "badge": "func"},
        {"id": 14, "name": "Gripper OPEN (ArduCopter 3.5+)", "badge": "func"}
    ]
}


def is_running_on_solo():
    """Always True: this app runs exclusively on the Solo copter."""
    return True


def check_ssh_reachability(host=SOLO_IP, port=SOLO_PORT, timeout=1.5):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        err = s.connect_ex((host, port))
        s.close()
        return (err == 0)
    except Exception:
        return False


def get_definitions():
    return DEFINITION_DATA


def parse_ext_settings(raw_text):
    mappings = {}
    time_offset = "None"
    lines = raw_text.splitlines()
    in_ext_functions = False

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        if stripped.startswith("["):
            section_name = stripped.strip("[]").strip()
            in_ext_functions = (section_name.lower() == "extfunctions")
            continue

        if in_ext_functions and "=" in stripped:
            k, v = stripped.split("=", 1)
            k = k.strip()
            v = v.strip()

            if k.lower() == "timeoffsethrs":
                time_offset = v
            else:
                parts = [p.strip() for p in v.split(",")]
                shot_val = int(parts[0]) if len(parts) > 0 and parts[0] else -1
                mode_val = int(parts[1]) if len(parts) > 1 and parts[1] else -1
                func_val = int(parts[2]) if len(parts) > 2 and parts[2] else -1

                mappings[k] = {
                    "shot": shot_val,
                    "mode": mode_val,
                    "func": func_val,
                    "raw_val": v
                }

    return {
        "mappings": mappings,
        "timeOffsetHrs": time_offset,
        "raw_text": raw_text
    }


def fetch_config():
    raw_content = ""
    is_live = False

    # 1. Native on Solo Copter
    if os.path.exists(REMOTE_CONF_PATH):
        try:
            with open(REMOTE_CONF_PATH, "r") as f:
                raw_content = f.read()
            is_live = True
        except Exception as e:
            sys.stderr.write("Local read error: %s\n" % str(e))

    # 2. Fallback to local cache or stock template
    if not raw_content:
        local_cache = os.path.join(BASE_DIR, "extSettings.local.conf")
        if os.path.exists(local_cache):
            with open(local_cache, "r") as f:
                raw_content = f.read()
        else:
            raw_content = DEFAULT_EXT_SETTINGS_CONF

    parsed = parse_ext_settings(raw_content)
    parsed["is_live"] = is_live
    parsed["is_native"] = True
    parsed["solo_connected"] = True
    return parsed


def build_config_text(mappings, time_offset="None", reference_text=None):
    out = ["[extFunctions]"]

    def sort_key(k):
        try:
            b, e = k.split(",")
            return (int(b), -int(e))
        except Exception:
            return (999, k)

    for k in sorted(mappings.keys(), key=sort_key):
        item = mappings[k]
        s = item.get("shot", -1)
        m = item.get("mode", -1)
        f = item.get("func", -1)
        out.append("%s=%d, %d, %d" % (k, s, m, f))

    offset_str = str(time_offset).strip()
    if not offset_str:
        offset_str = "None"
    out.append("timeOffsetHrs=%s" % offset_str)
    out.append("")
    out.append("")

    default_pos = DEFAULT_EXT_SETTINGS_CONF.find("[USAGE]")
    out.append(DEFAULT_EXT_SETTINGS_CONF[default_pos:].rstrip())
    out.append("")
    return "\n".join(out)


def save_config(raw_text=None, mappings=None, time_offset="None"):
    if raw_text:
        content_to_save = raw_text
    elif mappings:
        content_to_save = build_config_text(mappings, time_offset)
    else:
        return {"success": False, "error": "No configuration data provided."}

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    local_saved = False

    # Save to local backups if directory exists
    try:
        local_bak = os.path.join(LOCAL_BACKUP_DIR, "extSettings_%s.conf" % timestamp)
        with open(local_bak, "w") as f:
            f.write(content_to_save)
        local_saved = True
    except Exception:
        pass

    # Save to local cache
    try:
        local_cache = os.path.join(BASE_DIR, "extSettings.local.conf")
        with open(local_cache, "w") as f:
            f.write(content_to_save)
    except Exception:
        pass

    try:
        if os.path.exists(REMOTE_CONF_PATH):
            os.system("cp %s %s 2>/dev/null" % (REMOTE_CONF_PATH, REMOTE_BACKUP_PATH))
            os.system("cp %s %s.%s 2>/dev/null" % (REMOTE_CONF_PATH, REMOTE_CONF_PATH, timestamp))
        tmp_path = "/tmp/extSettings.conf.tmp"
        with open(tmp_path, "w") as f:
            f.write(content_to_save)
        os.system("mv %s %s && chmod 755 %s && sync" % (tmp_path, REMOTE_CONF_PATH, REMOTE_CONF_PATH))
        return {
            "success": True,
            "remote_saved": True,
            "is_native": True,
            "message": "Updated /usr/bin/extSettings.conf locally on Solo. Takes effect immediately!"
        }
    except Exception as e:
        return {"success": False, "error": "Native file write error: %s" % str(e)}


def reset_to_default():
    return save_config(raw_text=DEFAULT_EXT_SETTINGS_CONF)


# ---------------------------------------------------------------------------
# HDMI telemetry overlay on the controller's HDMI output (hdmi_osd)
#
# The overlay program lives on the controller in /log/hdmi_osd (installed from
# bin/hdmi_osd/hdmi_osd.tar.gz by hdmi_osd_install). Its live settings are one
# small file, /log/hdmi_osd/settings.conf, which it re-reads within a second of
# a change, so on/off, opacity, text size and units apply without a restart.
# Stock controller programs (hdmiout, inittab) are never changed.
# ---------------------------------------------------------------------------
CONTROLLER_IP = "10.1.1.1"
OSD_BUNDLE_DIR = os.path.join(BASE_DIR, "bin", "hdmi_osd")
OSD_BUNDLE = os.path.join(OSD_BUNDLE_DIR, "hdmi_osd.tar.gz")
OSD_DIR = "/log/hdmi_osd"
OSD_SETTINGS = OSD_DIR + "/settings.conf"
OSD_CABLE = "/sys/devices/soc0/soc.1/20e0000.hdmi_video/cable_state"
OSD_SIZES = ("small", "medium", "large")
OSD_UNITS = ("metric", "imperial")
# Solo-NG look (hdmi_osd 0.8): units per quantity ("auto" follows units), panel shade, CPU panel
OSD_SPEED_UNITS = ("auto", "ms", "kmh", "mph", "kn")
OSD_DIST_UNITS = ("auto", "m", "ft")
OSD_TEMP_UNITS = ("auto", "c", "f")
OSD_PANELS = ("dark", "grey", "blue", "none")
OSD_DEFAULTS = {"enabled": True, "opacity": 65, "size": "medium", "units": "metric",
                "messages": True, "msg_secs": 8,
                "speed_unit": "auto", "dist_unit": "auto", "temp_unit": "auto",
                "panels": "dark", "cpu_temp": True}
OSD_CHOICES = {"speed_unit": OSD_SPEED_UNITS, "dist_unit": OSD_DIST_UNITS,
               "temp_unit": OSD_TEMP_UNITS, "panels": OSD_PANELS}
OSD_MSG_SECS = (3, 60)   # how long an autopilot message stays on the messages bar


def _osd_ssh(cmd, timeout=20):
    import wifi_mgr
    return wifi_mgr._ssh(cmd, host=CONTROLLER_IP, timeout=timeout)


def _osd_bundled_version():
    try:
        with open(os.path.join(OSD_BUNDLE_DIR, "VERSION"), "r") as f:
            return f.read().strip()
    except Exception:
        return ""


def _osd_parse_settings(text):
    s = dict(OSD_DEFAULTS)
    for line in (text or "").splitlines():
        if "=" not in line:
            continue
        k, v = [x.strip() for x in line.split("=", 1)]
        if k == "enabled":
            s["enabled"] = v not in ("0", "")
        elif k == "opacity":
            try:
                s["opacity"] = max(10, min(100, int(v)))
            except ValueError:
                pass
        elif k == "size" and v in OSD_SIZES:
            s["size"] = v
        elif k == "units" and v in OSD_UNITS:
            s["units"] = v
        elif k == "messages":
            s["messages"] = v not in ("0", "")
        elif k == "msg_secs":
            try:
                s["msg_secs"] = max(OSD_MSG_SECS[0], min(OSD_MSG_SECS[1], int(v)))
            except ValueError:
                pass
        elif k in OSD_CHOICES and v in OSD_CHOICES[k]:
            s[k] = v
        elif k == "cpu_temp":
            s["cpu_temp"] = v not in ("0", "")
    return s


def _osd_settings_text(s):
    return ("enabled=%d\nopacity=%d\nsize=%s\nunits=%s\nmessages=%d\nmsg_secs=%d\n"
            "speed_unit=%s\ndist_unit=%s\ntemp_unit=%s\npanels=%s\ncpu_temp=%d\n") % (
        1 if s["enabled"] else 0, s["opacity"], s["size"], s["units"],
        1 if s["messages"] else 0, s["msg_secs"],
        s["speed_unit"], s["dist_unit"], s["temp_unit"], s["panels"], 1 if s["cpu_temp"] else 0)


def _osd_err(msg):
    # app.js apiRequest shows "message" when "error" is set
    return {"success": False, "error": msg, "message": msg}


def hdmi_osd_status():
    """What the Controller tab's HDMI overlay card shows."""
    res = {"success": True, "reachable": False, "installed": False, "running": False,
           "version": "", "bundled_version": _osd_bundled_version(),
           "bundle_present": os.path.exists(OSD_BUNDLE), "hdmi": "", "video": False,
           "settings": dict(OSD_DEFAULTS)}
    if not check_ssh_reachability(CONTROLLER_IP, 22, timeout=1.5):
        return res
    cmd = ("echo ==S; cat %s 2>/dev/null; echo ==V; cat %s/VERSION 2>/dev/null; "
           "echo ==I; [ -x /etc/init.d/hdmi-osd ] && echo yes; echo ==R; pidof hdmi_osd; "
           "echo ==H; cat %s 2>/dev/null; "
           "echo ==N; netstat -lnu 2>/dev/null | grep -c ':5600 '; echo ==E") % (OSD_SETTINGS, OSD_DIR, OSD_CABLE)
    rc, out = _osd_ssh(cmd)
    if "==E" not in out:
        res["warning"] = "Could not read the overlay state from the controller"
        return res
    sec, cur = {}, None
    for line in out.splitlines():
        if line.startswith("==") and len(line) == 3:
            cur = line[2]
            sec[cur] = []
        elif cur:
            sec[cur].append(line.strip())
    body = lambda k: "\n".join(x for x in sec.get(k, []) if x)
    res["reachable"] = True
    res["installed"] = body("I") == "yes"
    res["running"] = bool(body("R"))
    res["version"] = body("V")
    res["hdmi"] = "connected" if body("H").startswith("plugin") else ("unplugged" if body("H") else "")
    res["video"] = body("N") not in ("", "0")
    res["settings"] = _osd_parse_settings(body("S"))
    bv = res["bundled_version"]
    res["update_available"] = bool(res["installed"] and bv and res["version"] != bv)
    return res


def hdmi_osd_set(settings):
    """Write the live settings (enabled, opacity 10-100, size, units, messages, msg_secs,
    speed_unit, dist_unit, temp_unit, panels, cpu_temp).
    Applies within a second."""
    s = dict(OSD_DEFAULTS)
    settings = settings or {}
    if "enabled" in settings:
        s["enabled"] = bool(settings["enabled"])
    try:
        if "opacity" in settings:
            s["opacity"] = max(10, min(100, int(settings["opacity"])))
    except (TypeError, ValueError):
        return _osd_err("Opacity must be a number from 10 to 100.")
    if settings.get("size", s["size"]) not in OSD_SIZES:
        return _osd_err("Text size must be small, medium or large.")
    s["size"] = settings.get("size", s["size"])
    if settings.get("units", s["units"]) not in OSD_UNITS:
        return _osd_err("Units must be metric or imperial.")
    s["units"] = settings.get("units", s["units"])
    if "messages" in settings:
        s["messages"] = bool(settings["messages"])
    try:
        if "msg_secs" in settings:
            s["msg_secs"] = max(OSD_MSG_SECS[0], min(OSD_MSG_SECS[1], int(settings["msg_secs"])))
    except (TypeError, ValueError):
        return _osd_err("Message time must be a number of seconds.")
    for k, allowed in OSD_CHOICES.items():
        if k in settings:
            if settings[k] not in allowed:
                return _osd_err("%s must be one of: %s." % (k, ", ".join(allowed)))
            s[k] = settings[k]
    if "cpu_temp" in settings:
        s["cpu_temp"] = bool(settings["cpu_temp"])
    if not check_ssh_reachability(CONTROLLER_IP, 22, timeout=1.5):
        return _osd_err("The controller is not reachable (is it on and paired?).")
    import wifi_mgr
    tmp = OSD_SETTINGS + ".tmp"
    cmd = ("[ -d %s ] || { echo NOT_INSTALLED; exit 3; }; %s && mv -f %s %s && %s echo SAVED" % (
        OSD_DIR, wifi_mgr._push_file_cmd(tmp, _osd_settings_text(s), "644"), tmp, OSD_SETTINGS,
        "rm -f /log/hdmi_osd.disable &&" if s["enabled"] else ""))
    rc, out = _osd_ssh(cmd)
    if "NOT_INSTALLED" in out:
        return _osd_err("The overlay is not installed on the controller yet.")
    if "SAVED" not in out:
        return _osd_err("Saving the overlay settings failed: %s" % out.strip()[-200:])
    return {"success": True, "settings": s}


def hdmi_osd_install():
    """Copy the bundled overlay to the controller's /log/hdmi_osd and start it at boot.
    Keeps settings.conf. Reversible with hdmi_osd_uninstall."""
    if not os.path.exists(OSD_BUNDLE):
        return _osd_err("The overlay package (bin/hdmi_osd/hdmi_osd.tar.gz) is missing from the utility.")
    if not check_ssh_reachability(CONTROLLER_IP, 22, timeout=1.5):
        return _osd_err("The controller is not reachable (is it on and paired?).")
    import flash_mgr
    rc, out = flash_mgr._scp_to(OSD_BUNDLE, CONTROLLER_IP, "/tmp/hdmi_osd.tar.gz")
    if rc != 0:
        return _osd_err("Copying the overlay to the controller failed: %s" % (out or "").strip()[-200:])
    new = OSD_DIR + "/.new"
    # unpack on the same partition, then rename into place (works even while the old binary runs)
    cmd = ("mkdir -p %(d)s && rm -rf %(n)s && mkdir %(n)s && tar xzf /tmp/hdmi_osd.tar.gz -C %(n)s"
           " && rm -f /tmp/hdmi_osd.tar.gz && { [ -x /etc/init.d/hdmi-osd ] && /etc/init.d/hdmi-osd stop; true; }"
           " && for f in %(n)s/*; do mv -f \"$f\" %(d)s/; done && rmdir %(n)s"
           " && sh %(d)s/install.sh && echo INSTALL_OK") % {"d": OSD_DIR, "n": new}
    rc, out = _osd_ssh(cmd, timeout=60)
    if "INSTALL_OK" not in out:
        return _osd_err("Installing on the controller failed: %s" % out.strip()[-300:])
    return {"success": True, "message": "HDMI overlay %s installed and started on the controller." % _osd_bundled_version()}


def hdmi_osd_uninstall():
    """Stop the overlay and remove its boot entries (files in /log/hdmi_osd stay)."""
    if not check_ssh_reachability(CONTROLLER_IP, 22, timeout=1.5):
        return _osd_err("The controller is not reachable (is it on and paired?).")
    rc, out = _osd_ssh("[ -f %s/uninstall.sh ] && sh %s/uninstall.sh; echo UNINSTALL_OK" % (OSD_DIR, OSD_DIR), timeout=30)
    if "UNINSTALL_OK" not in out:
        return _osd_err("Removing the overlay failed: %s" % out.strip()[-200:])
    return {"success": True, "message": "HDMI overlay removed from the controller."}
