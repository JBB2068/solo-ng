#!/usr/bin/env python
# /opt/solo-openipc/bin/rc_bridge.py  (stock Python 2.7 only)
#
# Artoo sticks/buttons -> MAVLink RC_CHANNELS_OVERRIDE (#70) -> wfb_tx uplink,
# and WFB downlink MAVLink -> the stock stm32 daemon (UDP 5015), so the
# controller screen shows real vehicle telemetry.
#
# Inputs (all from the stock `stm32` daemon, which keeps owning /dev/ttymxc1):
#   - RC frames: 26 bytes <u64 ts_us><u16 seq><8 x u16 ch>, ~50 Hz. stm32 only
#     sends them to the IP in /var/run/solo.ip on UDP 5005. start-rc.sh writes
#     127.0.0.1 there and adds an iptables OUTPUT DNAT 127.0.0.1:5005 ->
#     127.0.0.1:RC_IN_PORT, because stm32 itself is bound to *:5005.
#     Stm32 channel order: 0 throttle, 1 roll, 2 pitch, 3 yaw (1000-2000, all
#     spring-centred at 1500), 4 unused (1000), 5 camera tilt target,
#     6 pause-button long-hold toggle (1000/2000), 7 tilt paddle (0-1000).
#     If a flight stick reads invalid the STM32 stops sending (by design), and
#     this bridge stops sending overrides after RC_STALE_MS, so the vehicle
#     falls back to its RC_OVERRIDE_TIME / failsafe handling.
#   - Button events: TCP 5016, 12 bytes <u64 ts><u8 id><u8 event><u16 mask>.
#
# Outputs:
#   - MAVLink v1 RC_CHANNELS_OVERRIDE at RC_RATE_HZ and a GCS HEARTBEAT at 1 Hz
#     (sysid GCS_SYSID=255) to 127.0.0.1:MAV_UPLINK_PORT (wfb_tx -u).
#   - MAVLink v1 frames to 127.0.0.1:SCREEN_PORT (stm32 forwards them to the
#     STM32). With 4.0.0 screen firmware (v1 / 0xFE only) v2 frames are converted
#     to v1 when the message id is < 256 and known to the stock pymavlink dialect;
#     with Open Solo 4.1.0+ firmware (/STM_VERSION >= 4.1.0) v2 passes through.
#
# Settings come from /opt/solo-openipc/etc/openipc.conf (KEY=VALUE lines).
# Writes only LOG_DIR and /var/run/solo-openipc-rc.status. Holding Preset 1 +
# Preset 2 for 3 s runs settings-mode.sh toggle (phone settings page).
# A long hold (~3 s) of Preset 1 (MENU_BUTTON) opens the HDMI settings menu
# (bin/menu.py) while the vehicle is disarmed; see MENU below and
# docs/hdmi-menu.md. A click / short hold of Preset 1 or 2 stays the STM32's
# gimbal preset (go to / save), as on the stock Solo.

import errno
import os
import select
import socket
import struct
import subprocess
import sys
import time

CONF = "/opt/solo-openipc/etc/openipc.conf"
STATUS_FILE = "/var/run/solo-openipc-rc.status"
# start-rc.sh runs bin/rc_tx (the C stick sender, build/rc_tx) when RC_SENDER=c and
# marks it with this file. Then rc_tx owns RC_IN_PORT and sends the overrides; this
# bridge gets each stick frame from it on RC_FWD_PORT and sends it the channel plan.
RCTX_RUN = "/var/run/solo-openipc-rctx.run"

DEFAULTS = {
    "RC_IN_PORT": "15005",
    "BUTTON_PORT": "5016",
    "MAV_UPLINK_PORT": "14560",
    "MAV_DOWNLINK_PORT": "14600",
    "SCREEN_PORT": "5015",
    "SCREEN_TELEMETRY": "1",
    "MAV_GCS_FWD": "",
    "OSD_PORT": "14650",
    "OSD_EXTRAS_PORT": "14591",
    "DVR_PORT": "5602",
    "DVR_DIR": "/log/solo-openipc/dvr",
    "DVR_AUTO_ARM": "0",
    "CAM_MAX_POWER_ARMED": "0",
    "TLOG_DIR": "/log/solo-openipc/tlog",
    "RC_RATE_HZ": "100",
    "RC_STALE_MS": "300",
    "RC_SENDER": "c",
    "RC_FWD_PORT": "15007",
    "RC_CTL_PORT": "15008",
    "GCS_SYSID": "255",
    "GCS_COMPID": "190",
    "TARGET_SYSID": "1",
    "TARGET_COMPID": "1",
    "RC_MAP": "roll pitch throttle yaw mode tilt ignore paddle",
    "RC_REVERSE": "",
    "RC_TRIM": "0 0 0 0 0 0 0 0",
    "RC_SCALE": "100 100 100 100 100 100 100 100",
    "RC_MIN": "1000",
    "RC_MAX": "2000",
    "MODE_PWM": "1165 1295 1425 1555 1685 1815",
    "MODE_BUTTONS": "rtl.press:RTL loiter.press:BRAKE",
    "PLANE_MODE_BUTTONS": "rtl.press:RTL loiter.press:LOITER a.press:FBWA a.short:CRUISE b.press:FBWB b.short:AUTO",
    "MODE_INITIAL": "0",
    "IDLE_SCREEN": "1",
    "IDLE_TEXT": "Solo-NG GS",
    "IDLE_AFTER_LOSS_S": "10",
    "IDLE_SLEEP_MIN": "0",
    "BUTTON_LABEL_A": "",
    "BUTTON_LABEL_B": "",
    "LOG_DIR": "/log/solo-openipc",
    "MENU": "1",
    "MENU_BUTTON": "preset1",
    "MENU_PORT": "14670",
    "MENU_CTL_PORT": "14671",
    "MENU_MAV_PORT": "14672",
    "MENU_IDLE_S": "120",
    "INPUT_PORT": "5021",
    "ZOOM_WHEEL": "1",
    "ZOOM_REVERSE": "0",
}

BUTTON_IDS = {"power": 0, "fly": 1, "rtl": 2, "loiter": 3, "pause": 3,
              "a": 4, "b": 5, "preset1": 6, "preset2": 7, "camera": 8}
# STM32 button events (OpenSolo artoo/src/button.h enum Event): Press 0,
# Release 1, ClickRelease 2 (released < 0.5 s), ShortHold 3 (> 0.5 s),
# Hold 4 (> 1.7 s), LongHold 5 (> 2.7 s), DoubleClick 6, HoldRelease 7,
# LongHoldRelease 8.
EV_PRESS, EV_RELEASE, EV_CLICK_RELEASE, EV_SHORT_HOLD, EV_LONG_HOLD = 0, 1, 2, 3, 5

# Flight mode buttons (MODE_BUTTONS): each of these buttons has three triggers,
#   press  a click (released within 0.5 s)
#   short  held more than 0.5 s and released before 2.7 s
#   long   held 2.7 s (fires while still held)
# and each trigger can pick an ArduCopter mode, sent as MAV_CMD_DO_SET_MODE, or
# "slotN": FLTMODE slot N on the RC_MAP "mode" channel (MODE_PWM).
#   MODE_BUTTONS="rtl.press:RTL loiter.press:BRAKE a.press:ALT_HOLD a.short:POSHOLD"
# Old style "a:1" means a.press:slot1.
# Fly is not configurable (Jon, 2026-12-08): a click is LOITER, a hold arms /
# takes off / lands (SOLO_BTN_CMDS), as on the stock Solo. LAND can't be put on a button either:
# landing in place is Fly hold only. Such entries are skipped with a log line.
MODE_BUTTON_NAMES = ("rtl", "loiter", "pause", "a", "b")
FIXED_BUTTONS = ("fly",)
NOT_ON_BUTTONS = ("LAND",)
TRIGGERS = ("press", "short", "long")
COPTER_MODE_NUMS = {"STABILIZE": 0, "ACRO": 1, "ALT_HOLD": 2, "AUTO": 3, "GUIDED": 4,
                    "LOITER": 5, "RTL": 6, "CIRCLE": 7, "LAND": 9, "DRIFT": 11, "SPORT": 13,
                    "FLIP": 14, "AUTOTUNE": 15, "POSHOLD": 16, "BRAKE": 17, "THROW": 18,
                    "GUIDED_NOGPS": 20, "SMART_RTL": 21, "FLOWHOLD": 22, "FOLLOW": 23,
                    "ZIGZAG": 24, "SYSTEMID": 25, "AUTO_RTL": 27}
PLANE_MODE_NUMS = {"MANUAL": 0, "CIRCLE": 1, "STABILIZE": 2, "TRAINING": 3, "ACRO": 4,
                   "FBWA": 5, "FBWB": 6, "CRUISE": 7, "AUTOTUNE": 8, "AUTO": 10,
                   "RTL": 11, "LOITER": 12, "TAKEOFF": 13, "AVOID_ADSB": 14, "GUIDED": 15,
                   "QSTABILIZE": 17, "QHOVER": 18, "QLOITER": 19, "QLAND": 20, "QRTL": 21,
                   "QAUTOTUNE": 22, "QACRO": 23, "THERMAL": 24}
MAV_CMD_DO_SET_MODE = 176

# Other button actions (Jon, 2026-12-14: "RC options like gripper, retracts"), for copters
# and planes alike, as Open Solo's extFunctions offers them on the Solo:
#   GEAR_UP / GEAR_DOWN        MAV_CMD_AIRFRAME_CONFIGURATION (all landing gear)
#   GRIPPER_OPEN / _CLOSE      MAV_CMD_DO_GRIPPER (gripper 1: release / grab)
#   GIMBAL_LOCK                toggle MAV_CMD_DO_MOUNT_CONTROL retract <-> RC targeting
#   SERVO<n>_LOW / _MID / _HIGH   MAV_CMD_DO_SET_SERVO n = 5..10, 1000 / 1500 / 2000 us
#   RC<n>_LOW / _MID / _HIGH   output channel n = 5..8 of the RC override held at 1000 /
#                              1500 / 2000 until another button changes it (whatever
#                              RC_MAP has there): for RCn_OPTION switches.
MAV_CMD_AIRFRAME_CONFIGURATION = 2520
MAV_CMD_DO_GRIPPER = 211
MAV_CMD_DO_MOUNT_CONTROL = 205
MAV_CMD_DO_SET_SERVO = 183
AUX_PWM = (("LOW", 1000), ("MID", 1500), ("HIGH", 2000))
AUX_ACTIONS = {"GEAR_UP": ("cmd", MAV_CMD_AIRFRAME_CONFIGURATION, -1.0, 1.0, "Gear up"),
               "GEAR_DOWN": ("cmd", MAV_CMD_AIRFRAME_CONFIGURATION, -1.0, 0.0, "Gear down"),
               "GRIPPER_OPEN": ("cmd", MAV_CMD_DO_GRIPPER, 1.0, 0.0, "Gripper open"),
               "GRIPPER_CLOSE": ("cmd", MAV_CMD_DO_GRIPPER, 1.0, 1.0, "Gripper close"),
               "GIMBAL_LOCK": ("gimbal", "Gimbal lock")}
for _n in range(5, 11):
    for _lvl, _pwm in AUX_PWM:
        AUX_ACTIONS["SERVO%d_%s" % (_n, _lvl)] = ("cmd", MAV_CMD_DO_SET_SERVO, float(_n), float(_pwm),
                                                 "Servo %d %s" % (_n, _lvl.lower()))
for _n in range(5, 9):
    for _lvl, _pwm in AUX_PWM:
        AUX_ACTIONS["RC%d_%s" % (_n, _lvl)] = ("rc", _n, _pwm, "RC%d %s" % (_n, _lvl.lower()))
MODE_SEND_S = 2.0          # resend DO_SET_MODE until the HEARTBEAT shows the mode

# The STM32's Fly / Pause buttons and its kill switch (A + B + Pause held while
# armed) send COMMAND_LONGs addressed to the Solo's companion computer
# (MAV_COMP_ID_SYSTEM_CONTROL, 250), where shotmanager acted on them. There is
# no shotmanager in WFB-NG mode, and ArduCopter's own handlers for the Solo
# button commands may not be compiled in, so the bridge acts on them here with
# standard commands, which is what the screen's instructions promise:
#   Fly hold:   disarmed -> arm; armed on the ground -> LOITER + take off;
#               flying -> LAND
#   Fly click:  LOITER (Fly isn't a MODE_BUTTONS button)
#   Pause:      BRAKE  (only if MODE_BUTTONS doesn't already use Pause)
#   arm / disarm and the kill switch's force disarm: sent on to the autopilot
MAV_COMP_ID_SYSTEM_CONTROL = 250
MAV_CMD_COMPONENT_ARM_DISARM = 400
MAV_CMD_NAV_TAKEOFF = 22
MAV_CMD_SOLO_BTN_FLY_CLICK = 42001
MAV_CMD_SOLO_BTN_FLY_HOLD = 42002
MAV_CMD_SOLO_BTN_PAUSE_CLICK = 42003
SOLO_BTN_CMDS = (MAV_CMD_SOLO_BTN_FLY_CLICK, MAV_CMD_SOLO_BTN_FLY_HOLD,
                 MAV_CMD_SOLO_BTN_PAUSE_CLICK)
MAV_STATE_STANDBY = 3      # ArduCopter: landed (armed or not)
TAKEOFF_ALT_M = 3.0        # if the STM32 sends none
TAKEOFF_WAIT_S = 4.0       # give up on a takeoff that hasn't been accepted by then
BRAKE_TO_LOITER_S = 2.5    # Pause -> Brake -> Loiter, as ArduCopter's Solo pause does

# Hold Preset 1 + Preset 2 to toggle settings mode (phone page). The STM32 sends
# event 5 for a button held ~3 s (seen on Open Solo 4: 0 press, 2 click release,
# 5 held 3 s, 7/8 releases after a hold); the u16 mask is not a button bitmap.
# Both presets reporting "held" within SETTINGS_PAIR_S of each other = the combo.
EV_HELD = 5
EV_HOLD_RELEASE = 7       # released after 1.7-2.7 s: the STM32 saves a gimbal preset
EV_RELEASES = (EV_RELEASE, EV_CLICK_RELEASE, EV_HOLD_RELEASE, 8)
SETTINGS_BUTTONS = (BUTTON_IDS["preset1"], BUTTON_IDS["preset2"])
SETTINGS_PAIR_S = 1.5
SETTINGS_CMD = ["sh", "/opt/solo-openipc/settings-mode.sh", "toggle"]
SHOT_FILE = "/var/run/solo-openipc-shot.txt"   # top-bar text override (settings mode)

# A and B work the HDMI menu while it is open (no flight modes then).
AB_BUTTONS = (BUTTON_IDS["a"], BUTTON_IDS["b"])
# Solo-NG with an OpenIPC camera (VEHICLE=camera); back to stock from the settings
# page (Vehicle). WFB-NG with the 3DR Solo (A + B switch, fallback, adaptive FEC)
# was deleted on 2026-12-13.
CAMERA_FLAG = "/var/run/solo-openipc-camera"
SETTINGS_FLAG = "/var/run/solo-openipc-settings"
OSD_DISABLE_FLAG = "/var/run/solo-openipc-osd.disable"

# Camera button (a click): start / stop recording, like the stock Solo.
#   In camera mode the controller's DVR; otherwise ArduPilot's camera (e.g. SIYI via MNT1_TYPE 8 / CAM1_TYPE 4):
#   MAV_CMD_VIDEO_START_CAPTURE / STOP_CAPTURE, state from the COMMAND_ACK.
# The state goes to the HDMI OSD as "rec=0|1;res=..." text on OSD_EXTRAS_PORT.
CAMERA_BUTTON = BUTTON_IDS["camera"]
MAV_CMD_VIDEO_START_CAPTURE = 2500
MAV_CMD_VIDEO_STOP_CAPTURE = 2501
CAM_WAIT_S = 2.5          # resend the camera command until the ACK, this long

# Zoom wheel (ZOOM_WHEEL=1): the thumbwheel between Preset 1 and Preset 2 (the STM32's
# "gimbal rate" input, which it only uses for the preset sweep speed) zooms ArduPilot's
# camera (SIYI). The stm32 daemon reports it 0-1000 in its input reports (TCP
# INPUT_PORT 5021, msg 2003). Its position is the zoom: MAV_CMD_SET_CAMERA_ZOOM with
# ZOOM_TYPE_RANGE, 0 % = widest, 100 % = full zoom (ZOOM_REVERSE=1 turns it round).
# Not while the HDMI menu is open.
MAV_CMD_SET_CAMERA_ZOOM = 531
ZOOM_TYPE_RANGE = 2
ZOOM_STEP_PCT = 2         # send when the wheel moved this much
ZOOM_TX_S = 0.2           # at most 5 zoom commands a second
INPUT_REPORT_LEN = 24     # u32 id 2003, u32 len, u64 time, u16 gimbal y, u16 rate, u16 batt, u16 spare

# HDMI settings menu (bin/menu.py draws it through hdmi_osd). The bridge owns the
# safety side, menu.py only the menu:
#   - a long hold (~3 s, event 5) of MENU_BUTTON opens it, only while the
#     vehicle is (last known) DISARMED; a click or another long hold closes it.
#     Clicks (go to preset) and 1.7-2.7 s holds (save preset) are left to the
#     STM32's gimbal presets.
#   - while it is open the right stick (roll / pitch) and the buttons go to menu.py
#     as text on 127.0.0.1:MENU_PORT ("stick r p t y", "btn id event", "open",
#     "close why"), the RC override keeps running at full rate with roll and
#     pitch held at 1500, and A / B do menu work instead of flight modes.
#   - it closes at once when the vehicle arms, the left stick (throttle / yaw)
#     moves, Fly, Home or Pause is pressed, settings mode starts, menu.py stops
#     answering, or after MENU_IDLE_S without input. menu.py sends "alive" (1 s)
#     and "close" to MENU_CTL_PORT. The stick
#     link itself is never paused.
#   - a copy of the downlink MAVLink goes to MENU_MAV_PORT (parameter replies).
MENU_STICK_HZ = 20
MENU_LEFT_CLOSE = 250      # us from centre on throttle or yaw closes the menu
MENU_ALIVE_S = 4.0
FLIGHT_BUTTONS = (BUTTON_IDS["fly"], BUTTON_IDS["rtl"], BUTTON_IDS["pause"])
PAUSE_BUTTON = BUTTON_IDS["pause"]   # in the menu: Save to vehicle (doesn't close it)

UINT16_MAX = 65535   # RC_CHANNELS_OVERRIDE: "ignore this channel"


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


try:
    import Queue as queue       # Python 2.7 on the controller
except ImportError:
    import queue
import threading

_BG_FLUSH = object()


class BgFile(object):
    """A file written by its own thread. The flight log lives on the controller's flash,
    and a write or flush there can wait a second or more while the kernel writes out other
    data (the DVR recording, most of all). Done in the main loop, that wait stopped the
    sticks: the bench measured pauses up to 1.4 s, and in flight one passed RC_OVERRIDE_TIME
    and the copter went to RTL (2026-12-18). Here open, write, flush and close only queue."""

    def __init__(self, path, maxq=20000):
        self.path = path
        self.q = queue.Queue(maxq)
        self.dropped = 0
        t = threading.Thread(target=self._run)
        t.daemon = True
        t.start()

    def _put(self, item):
        try:
            self.q.put_nowait(item)
        except queue.Full:
            self.dropped += 1       # the flash is far behind: lose log data, never sticks

    def write(self, data):
        self._put(data)

    def flush(self):
        self._put(_BG_FLUSH)

    def close(self):
        self._put(None)

    def _run(self):
        try:
            fp = open(self.path, "wb")
        except (IOError, OSError) as e:
            log("tlog open failed: %s" % e)
            fp = None
        while True:
            item = self.q.get()
            if item is None:
                break
            if fp is None:
                continue
            try:
                if item is _BG_FLUSH:
                    fp.flush()
                else:
                    fp.write(item)
            except (IOError, OSError):
                pass
        if fp is not None:
            try:
                fp.close()
            except (IOError, OSError):
                pass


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
            q = v[0]
            end = v.find(q, 1)
            v = v[1:end] if end > 0 else v[1:]
        else:
            v = v.split("#", 1)[0].strip()
        cfg[k] = v
    f.close()
    return cfg


# ---------------------------------------------------------------- MAVLink v1

def x25crc(data, crc=0xFFFF):
    for ch in data:
        tmp = ord(ch) ^ (crc & 0xFF)
        tmp = (tmp ^ (tmp << 4)) & 0xFF
        crc = ((crc >> 8) ^ (tmp << 8) ^ (tmp << 3) ^ (tmp >> 4)) & 0xFFFF
    return crc


class MavV1Writer(object):
    def __init__(self, sysid, compid):
        self.sysid = sysid
        self.compid = compid
        self.seq = 0

    def frame(self, msgid, crc_extra, payload):
        hdr = struct.pack("<BBBBB", len(payload), self.seq, self.sysid,
                          self.compid, msgid)
        self.seq = (self.seq + 1) & 0xFF
        crc = x25crc(hdr + payload + chr(crc_extra))
        return "\xfe" + hdr + payload + struct.pack("<H", crc)

    def rc_override(self, tsys, tcomp, ch):
        # wire order: 8 x uint16 chan1..8, target_system, target_component
        payload = struct.pack("<8HBB", *(list(ch) + [tsys, tcomp]))
        return self.frame(70, 124, payload)

    def heartbeat(self):
        # custom_mode, type=MAV_TYPE_GCS(6), autopilot=INVALID(8),
        # base_mode=0, system_status=ACTIVE(4), mavlink_version=3
        payload = struct.pack("<IBBBBB", 0, 6, 8, 0, 4, 3)
        return self.frame(0, 50, payload)

    def command_long(self, tsys, tcomp, command, p1, p2=0, p7=0):
        # wire order: param1..7 (float), command u16, target_system,
        # target_component, confirmation
        payload = struct.pack("<7fHBBB", p1, p2, 0, 0, 0, 0, p7, command,
                              tsys, tcomp, 0)
        return self.frame(76, 152, payload)

    def request_data_stream(self, tsys, tcomp, stream_id=0, rate_hz=4, start=1):
        # REQUEST_DATA_STREAM (#66, CRC_EXTRA 148): wakes ArduPilot telemetry streams
        payload = struct.pack("<HBBBB", rate_hz, tsys, tcomp, stream_id, start)
        return self.frame(66, 148, payload)


def command_long_info(fr):
    """(command, param1, target_component) of a v1 COMMAND_LONG frame, else None.
    v1 frame: fe len seq sys comp msgid | payload: param1..7 (28 bytes),
    command u16, target_system, target_component, confirmation | crc."""
    if len(fr) < 41 or ord(fr[5]) != 76:
        return None
    return (struct.unpack("<H", fr[34:36])[0], struct.unpack("<f", fr[6:10])[0],
            ord(fr[37]))


def retarget_command_long(fr, tcomp):
    """The same v1 COMMAND_LONG frame (same sender and seq) with a new
    target_component and CRC."""
    body = fr[1:37] + chr(tcomp) + fr[38:39]
    return "\xfe" + body + struct.pack("<H", x25crc(body + chr(152)))


# What main() itself reads (armed state, mode, acks, the STM32's commands): known even
# without pymavlink. msgid -> (crc_extra, v1 payload length)
OWN_MSGS = {0: (50, 9), 1: (124, 31), 11: (89, 6), 24: (24, 30), 30: (39, 28), 33: (104, 28),
            74: (20, 20), 76: (152, 33), 77: (143, 3)}


def build_v1_table():
    """msgid -> (crc_extra, v1 payload length), from the stock pymavlink. Open Solo 4.0.0 has
    pymavlink 1.x (classes with "format"), 4.1.0 has 2.4.37 (a struct.Struct "unpacker")."""
    table = dict(OWN_MSGS)
    try:
        from pymavlink.dialects.v10 import ardupilotmega as dialect
        for msgid, cls in dialect.mavlink_map.items():
            if msgid < 256:
                fmt = getattr(cls, "format", None)
                table[msgid] = (cls.crc_extra, struct.calcsize(fmt) if fmt else cls.unpacker.size)
    except Exception, e:
        log("pymavlink table unavailable (%s); few v2 messages can be converted to v1" % e)
    return table


def version_at_least(v, want):
    """True if version string v (e.g. '4.1.0', '4.1.0-ng1') is >= want ('4.1.0')."""
    def nums(s):
        out = []
        for p in s.strip().split("-")[0].split("."):
            if not p.isdigit():
                break
            out.append(int(p))
        return out
    have = nums(v or "")
    return bool(have) and have >= nums(want)


def stm_mavlink2(path="/STM_VERSION"):
    """True when the controller's STM32 firmware speaks MAVLink2 (Open Solo 4.1.0 or later).
    4.0.0 and 4.0.0-ngN only accept v1. Signing is never used."""
    try:
        f = open(path)
        try:
            return version_at_least(f.readline(), "4.1.0")
        finally:
            f.close()
    except (IOError, OSError):
        return False


class MavStream(object):
    """Re-frames a MAVLink byte stream (v1 and v2) split across datagrams."""

    def __init__(self, v1_table, pass_v2=None):
        self.buf = ""
        self.v1_table = v1_table
        # Open Solo 4.1.0+ screen firmware takes v2 itself: pass it through unchanged
        self.pass_v2 = stm_mavlink2() if pass_v2 is None else pass_v2
        self.v1 = 0
        self.v2_converted = 0
        self.v2_dropped = 0
        self.junk = 0

    def feed(self, data):
        """The complete frames to send on, as strings: v1, and v2 unchanged with pass_v2."""
        return [f for f in [self.passed(f) for f in self.split(data)] if f]

    def feed_both(self, data):
        """(v1 frames to read here, frames to send on). With pass_v2 a v2 frame is sent on
        unchanged and also converted, because everything that looks into a frame here (armed
        state, mode, COMMAND_ACK, the STM32's commands) reads v1 offsets. The first list has
        (v1 frame, frame to send on) pairs, without the v2 messages v1 can't carry."""
        read, on = [], []
        for f in self.split(data):
            v1 = f if f[0] == "\xfe" else self.v2_to_v1(f, ord(f[1]))
            f = self.passed(f, v1)
            if f:
                on.append(f)
            if v1:
                read.append((v1, f))
        return read, on

    def passed(self, f, v1=None):
        """The frame to send on for a frame that came in, None if there is none."""
        if f[0] == "\xfe":
            self.v1 += 1
            return f
        if not self.pass_v2:
            f = v1 or self.v2_to_v1(f, ord(f[1]))
        if f:
            self.v2_converted += 1
        else:
            self.v2_dropped += 1
        return f

    def split(self, data):
        """The complete v1 and v2 frames, as they came."""
        self.buf += data
        out = []
        buf = self.buf
        i = 0
        n = len(buf)
        while i < n:
            c = buf[i]
            if c == "\xfe":
                if n - i < 8:
                    break
                flen = ord(buf[i + 1]) + 8
                if n - i < flen:
                    break
                out.append(buf[i:i + flen])
                i += flen
            elif c == "\xfd":
                if n - i < 12:
                    break
                plen = ord(buf[i + 1])
                incompat = ord(buf[i + 2])
                flen = plen + 12 + (13 if incompat & 1 else 0)
                if n - i < flen:
                    break
                out.append(buf[i:i + flen])
                i += flen
            else:
                self.junk += 1
                i += 1
        self.buf = buf[i:]
        if len(self.buf) > 4096:
            self.buf = ""
        return out

    def v2_to_v1(self, f, plen):
        # v2: fd len incompat compat seq sys comp msgid(3) payload crc(2) [sig]
        msgid = ord(f[7]) | (ord(f[8]) << 8) | (ord(f[9]) << 16)
        info = self.v1_table.get(msgid)
        if msgid > 255 or info is None:
            return None
        crc_extra, v1len = info
        payload = f[10:10 + plen]
        crc = struct.unpack("<H", f[10 + plen:12 + plen])[0]
        if x25crc(f[1:10 + plen] + chr(crc_extra)) != crc:
            return None
        # v2 trims trailing zero bytes and may carry extension fields
        payload = (payload + "\0" * v1len)[:v1len]
        hdr = struct.pack("<BBBBB", v1len, ord(f[4]), ord(f[5]), ord(f[6]), msgid)
        return "\xfe" + hdr + payload + struct.pack(
            "<H", x25crc(hdr + payload + chr(crc_extra)))


LINK_HDR_LEN = 56
LINK_MAX_PAYLOAD = 1444


def send_link_packets(sock, dst, frames, seq):
    """stm32 reads 5015 as SoloLink LinkPackets, not raw MAVLink
    (OpenSolo util/link_packet.h): 5 x u64 timestamps (tf_recv, tf_send,
    tc_recv, tc_send, stm_recv), u32 seq, u32 data1 (payload bytes), u32 data2,
    u32 data3, then back-to-back MAVLink v1 frames (max 1444 bytes)."""
    batch = []
    used = 0
    for f in frames + [None]:
        if f is None or used + len(f) > LINK_MAX_PAYLOAD:
            if batch:
                now_us = int(time.time() * 1e6)
                payload = "".join(batch)
                hdr = struct.pack("<QQQQQIIII", now_us, now_us, now_us, now_us, 0,
                                  seq & 0xFFFFFFFF, len(payload), 0, 0)
                sock.sendto(hdr + payload, dst)
                seq += 1
            batch = []
            used = 0
        if f is not None:
            batch.append(f)
            used += len(f)
    return seq


# ---------------------------------------------------------------- RC mapping

class RcMapper(object):
    SOURCES = ("throttle", "roll", "pitch", "yaw", "unused", "tilt", "pause",
               "paddle", "mode", "release", "ignore")

    def __init__(self, cfg):
        self.map = cfg["RC_MAP"].split()
        if len(self.map) != 8:
            raise ValueError("RC_MAP needs 8 entries")
        for s in self.map:
            if s not in self.SOURCES and not s.isdigit():
                raise ValueError("RC_MAP: unknown source %r" % s)
        self.reverse = set(int(x) for x in cfg["RC_REVERSE"].split())
        self.trim = [int(x) for x in cfg["RC_TRIM"].split()]
        self.scale = [int(x) for x in cfg["RC_SCALE"].split()]
        if len(self.trim) != 8 or len(self.scale) != 8:
            raise ValueError("RC_TRIM and RC_SCALE need 8 entries")
        self.lo = int(cfg["RC_MIN"])
        self.hi = int(cfg["RC_MAX"])
        self.mode_pwm = [int(x) for x in cfg["MODE_PWM"].split()]
        self.mode_slot = int(cfg["MODE_INITIAL"])
        self.btn_ch = {}             # output channel -> PWM held by a button (AUX_ACTIONS RCn_*)

    def channels(self, raw):
        src = {
            "throttle": raw[0], "roll": raw[1], "pitch": raw[2], "yaw": raw[3],
            "unused": raw[4], "tilt": raw[5], "pause": raw[6],
            "paddle": 1000 + raw[7],
        }
        out = []
        for i, name in enumerate(self.map):
            chan = i + 1
            if name == "release":
                out.append(0)
                continue
            if name == "ignore":
                out.append(UINT16_MAX)
                continue
            if name == "mode":
                if self.mode_slot < 1:
                    out.append(UINT16_MAX)   # no mode chosen yet: leave it alone
                    continue
                v = self.mode_pwm[self.mode_slot - 1]
            elif name.isdigit():
                v = int(name)                # fixed PWM value
            else:
                v = src[name]
            v = 1500 + (v - 1500) * self.scale[i] / 100.0
            if chan in self.reverse:
                v = 3000 - v
            v = int(round(v)) + self.trim[i]
            out.append(max(self.lo, min(self.hi, v)))
        for chan, v in self.btn_ch.items():
            out[chan - 1] = v
        return out

    def plan(self, centre_rp=False):
        """channels() as 8 specs for bin/rc_tx (see build/rc_tx/rc_tx.c): x<out> as it is,
        s<stick>,<add>,<scale>,<rev>,<trim> or v<value>,<scale>,<rev>,<trim> transformed.
        centre_rp: roll and pitch held at 1500 (the HDMI menu)."""
        idx = {"throttle": 0, "roll": 1, "pitch": 2, "yaw": 3, "unused": 4, "tilt": 5,
               "pause": 6, "paddle": 7}
        out = []
        for i, name in enumerate(self.map):
            chan = i + 1
            if chan in self.btn_ch:
                out.append("x%d" % self.btn_ch[chan])
                continue
            if name == "release":
                out.append("x0")
                continue
            if name == "ignore" or (name == "mode" and self.mode_slot < 1):
                out.append("x%d" % UINT16_MAX)
                continue
            tail = ",%d,%d,%d" % (self.scale[i], 1 if chan in self.reverse else 0, self.trim[i])
            if name == "mode":
                out.append("v%d" % self.mode_pwm[self.mode_slot - 1] + tail)
            elif name.isdigit():
                out.append("v%d" % int(name) + tail)
            elif centre_rp and name in ("roll", "pitch"):
                out.append("v1500" + tail)
            else:
                out.append("s%d,%d" % (idx[name], 1000 if name == "paddle" else 0) + tail)
        return out


# ---------------------------------------------------------------- mode buttons

def parse_mode_buttons(text, mode_nums=None):
    """MODE_BUTTONS -> {(button_id, trigger): ("mode", number, name) or ("slot", n)}."""
    if mode_nums is None:
        mode_nums = COPTER_MODE_NUMS
    out = {}
    for item in text.split():
        if ":" not in item:
            raise ValueError("MODE_BUTTONS: %r is not button.trigger:MODE" % item)
        key, val = item.split(":", 1)
        name, _, trig = key.lower().partition(".")
        trig = trig or "press"
        if name in FIXED_BUTTONS:
            log("MODE_BUTTONS: %s skipped, Fly is fixed (click Loiter, hold arm/take off/land)" % item)
            continue
        if val.upper() in NOT_ON_BUTTONS and mode_nums is COPTER_MODE_NUMS:
            log("MODE_BUTTONS: %s skipped, landing in place is Fly hold only" % item)
            continue
        if name not in MODE_BUTTON_NAMES or trig not in TRIGGERS:
            raise ValueError("MODE_BUTTONS: unknown button or trigger %r" % key)
        v = val.upper()
        if v in AUX_ACTIONS:
            out[(BUTTON_IDS[name], trig)] = ("aux", v, AUX_ACTIONS[v][-1])
            continue
        if v.startswith("SLOT"):
            v = v[4:]
        if v.isdigit():
            if int(v) == 0:
                continue
            if int(v) > 6:
                raise ValueError("MODE_BUTTONS: slot %s is not 1-6" % v)
            out[(BUTTON_IDS[name], trig)] = ("slot", int(v))
        elif v in mode_nums:
            out[(BUTTON_IDS[name], trig)] = ("mode", mode_nums[v], v)
        elif v not in ("", "NONE"):
            raise ValueError("MODE_BUTTONS: unknown mode %r" % val)
    return out


class ButtonTriggers(object):
    """Turns the STM32's button events into press / short / long triggers for the
    buttons that have a MODE_BUTTONS action."""

    def __init__(self, actions):
        self.actions = actions
        self.state = {}

    def event(self, bid, ev, now):
        fired = []
        s = self.state.setdefault(bid, {"short": False, "long": False})
        if ev == EV_PRESS:
            s["short"] = s["long"] = False
        elif ev == EV_CLICK_RELEASE:
            fired.append((bid, "press"))
        elif ev == EV_SHORT_HOLD:
            s["short"] = True
        elif ev == EV_LONG_HOLD:
            s["long"] = True
            fired.append((bid, "long"))
        elif ev == EV_RELEASE:
            if s["short"] and not s["long"]:
                fired.append((bid, "short"))
            s["short"] = False
        return [f for f in fired if f in self.actions]


# ---------------------------------------------------------------- main loop

class InputClient(object):
    """The stm32 daemon's input reports (TCP 5021): the gimbal rate wheel, 0-1000."""

    def __init__(self, port):
        self.port = port
        self.sock = None
        self.buf = ""
        self.next_try = 0
        self.wheel = None

    def connect(self, now):
        if self.sock or now < self.next_try:
            return
        self.next_try = now + 5.0
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        try:
            s.connect(("127.0.0.1", self.port))
        except socket.error, e:
            s.close()
            log("input report port %d: %s" % (self.port, e))
            return
        s.setblocking(0)
        self.sock = s
        self.buf = ""
        log("connected to input reports on tcp %d" % self.port)

    def read(self):
        try:
            d = self.sock.recv(4096)
        except socket.error, e:
            if e.args[0] in (errno.EAGAIN, errno.EWOULDBLOCK):
                return
            d = ""
        if not d:
            log("input report connection closed")
            self.sock.close()
            self.sock = None
            self.wheel = None
            return
        self.buf += d
        while len(self.buf) >= INPUT_REPORT_LEN:
            msg_id, ln, ts, gy, rate, batt, spare = struct.unpack("<IIQHHHH", self.buf[:INPUT_REPORT_LEN])
            self.buf = self.buf[INPUT_REPORT_LEN:]
            if msg_id != 2003:
                self.buf = ""       # out of step: drop and wait for the next whole one
                return
            self.wheel = min(1000, rate)


class ButtonClient(object):
    def __init__(self, port):
        self.port = port
        self.sock = None
        self.buf = ""
        self.next_try = 0

    def connect(self, now):
        if self.sock or now < self.next_try:
            return
        self.next_try = now + 2.0
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        try:
            s.connect(("127.0.0.1", self.port))
        except socket.error, e:
            s.close()
            log("button port %d: %s" % (self.port, e))
            return
        s.setblocking(0)
        self.sock = s
        self.buf = ""
        log("connected to button events on tcp %d" % self.port)

    def close(self):
        if self.sock:
            self.sock.close()
        self.sock = None

    def read(self):
        try:
            d = self.sock.recv(1024)
        except socket.error, e:
            if e.args[0] in (errno.EAGAIN, errno.EWOULDBLOCK):
                return []
            d = ""
        if not d:
            log("button connection closed")
            self.close()
            return []
        self.buf += d
        events = []
        while len(self.buf) >= 12:
            ts, bid, ev, mask = struct.unpack("<QBBH", self.buf[:12])
            self.buf = self.buf[12:]
            events.append((bid, ev, mask))
        return events

    def set_shot(self, text):
        if not self.sock or not text:
            return
        # The NUL goes along: the stm32 daemon sends only the given bytes and the STM32
        # reads its receive buffer up to a NUL, so without it the leftovers of a longer
        # earlier message (e.g. a screen_page text page) show after the text.
        text = text[:20] + "\0"
        # ARTOO_MSG_SET_SHOT_STRING (2002): id, len, str (top bar on flight screens)
        try:
            self.sock.send(struct.pack("<II%ds" % len(text), 2002, len(text), text))
        except socket.error, e:
            log("set_shot: %s" % e)

    def set_label(self, button_id, text):
        if not self.sock or not text:
            return
        text = text[:19]
        # ARTOO_MSG_SET_BUTTON_STRING (2001): id, len, button, event, shot, mask, str
        pkt = struct.pack("<IIBBbb%ds" % len(text), 2001, 4 + len(text),
                          button_id, 0, -1, 1, text)
        try:
            self.sock.send(pkt)
        except socket.error, e:
            log("set_label: %s" % e)


def spawn(cmd):
    """Run a script detached from our stdout; the caller keeps the Popen to reap it."""
    devnull = open(os.devnull, "w")
    try:
        return subprocess.Popen(cmd, stdout=devnull, stderr=devnull, close_fds=True)
    finally:
        devnull.close()


def video_alive(log_path, now):
    """True if wfb_rx-video.log logged >0 incoming packets in the last 3 s."""
    try:
        st = os.stat(log_path)
        if now - st.st_mtime > 3.0:
            return False
        f = open(log_path, "rb")
        try:
            f.seek(max(0, st.st_size - 512))
            tail = f.read()
        finally:
            f.close()
        for line in reversed(tail.splitlines()):
            parts = line.split("\t")
            if len(parts) >= 3 and parts[1] == "PKT":
                return int(parts[2].split(":", 1)[0]) > 0
    except (IOError, OSError, ValueError):
        pass
    return False


def main():
    cfg = load_conf(CONF)
    children = []           # settings-mode.sh runs, reaped with poll()
    rate = float(cfg["RC_RATE_HZ"])
    stale = int(cfg["RC_STALE_MS"]) / 1000.0
    tsys = int(cfg["TARGET_SYSID"])
    tcomp = int(cfg["TARGET_COMPID"])
    mapper = RcMapper(cfg)
    veh_is_plane = False
    try:
        copter_actions = parse_mode_buttons(cfg["MODE_BUTTONS"], COPTER_MODE_NUMS)
        plane_actions = parse_mode_buttons(cfg["PLANE_MODE_BUTTONS"], PLANE_MODE_NUMS)
        mode_actions = copter_actions
    except (ValueError, KeyError), e:
        log("%s; mode buttons off" % e)
        mode_actions = copter_actions = plane_actions = {}
    triggers = ButtonTriggers(mode_actions)
    mode_cmds = any(a[0] == "mode" for a in mode_actions.values())
    mode_req = None         # (custom_mode, name, until) while asking the FC to switch
    next_mode_tx = 0.0
    veh_mode = None         # custom_mode in the last vehicle HEARTBEAT
    writer = MavV1Writer(int(cfg["GCS_SYSID"]), int(cfg["GCS_COMPID"]))
    uplink = ("127.0.0.1", int(cfg["MAV_UPLINK_PORT"]))
    screen = ("127.0.0.1", int(cfg["SCREEN_PORT"]))
    screen_on = cfg["SCREEN_TELEMETRY"] == "1"
    gcs_fwd = []
    for hp in cfg["MAV_GCS_FWD"].split():
        h, p = hp.rsplit(":", 1)
        gcs_fwd.append((h, int(p)))
    if int(cfg["OSD_PORT"] or 0):
        gcs_fwd.append(("127.0.0.1", int(cfg["OSD_PORT"])))   # HDMI OSD (bin/osd.py)
    menu_on = cfg["MENU"] == "1"
    menu_btn = BUTTON_IDS.get(cfg["MENU_BUTTON"], BUTTON_IDS["preset1"])
    menu_dst = ("127.0.0.1", int(cfg["MENU_PORT"]))
    menu_ctl = None
    if menu_on:
        gcs_fwd.append(("127.0.0.1", int(cfg["MENU_MAV_PORT"])))
        menu_ctl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        menu_ctl.bind(("127.0.0.1", int(cfg["MENU_CTL_PORT"])))

    c_sender = os.path.exists(RCTX_RUN)
    rc_ctl = ("127.0.0.1", int(cfg["RC_CTL_PORT"]))
    plan_sent = None
    next_plan = 0.0
    rc_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rc_sock.bind(("127.0.0.1", int(cfg["RC_FWD_PORT"] if c_sender else cfg["RC_IN_PORT"])))
    # Non-blocking: each wake drains every queued stick frame and keeps only the
    # newest, so a busy loop can never fall behind and fly on old stick positions.
    rc_sock.setblocking(0)
    down_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    down_sock.bind(("127.0.0.1", int(cfg["MAV_DOWNLINK_PORT"])))
    out_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # Separate socket for the screen, so anything stm32 sends back
    # (STM32-originated MAVLink) can be told apart and passed up the link.
    scr_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    scr_sock.bind(("127.0.0.1", 0))

    buttons = ButtonClient(int(cfg["BUTTON_PORT"]))
    stream = MavStream(build_v1_table())
    try:
        import last_pos         # last known GPS position for finding a lost drone
        poslog = last_pos.PositionLog(tsys, log=log)
    except Exception, e:        # never let it stop the sticks
        log("last position off: %s" % e)
        poslog = None
    stm_stream = MavStream(build_v1_table())   # MAVLink the STM32 sends up
    log("rc_bridge up: rc<-udp:%s uplink->%s downlink<-udp:%s screen->%s rate=%s Hz map=%s%s"
        % (cfg["RC_FWD_PORT"] if c_sender else cfg["RC_IN_PORT"], uplink, cfg["MAV_DOWNLINK_PORT"], screen, rate,
           cfg["RC_MAP"], "; sticks sent by rc_tx" if c_sender else ""))

    raw = None
    raw_t = 0.0
    period = 1.0 / rate
    next_tx = time.time()
    next_hb = next_tx
    next_stat = next_tx + 1.0
    st = {"menu": 0, "rc_in": 0, "rc_bad": 0, "ovr_tx": 0, "stale": 0, "hb_tx": 0,
          "down_dgrams": 0, "screen_tx": 0, "stm32_up": 0, "mode_slot": 0}
    labelled = False
    link_seq = 0
    rc_fresh = False        # a stick frame arrived since the last override
    last_ovr_t = 0.0

    # Idle screen: while no real vehicle is heard, tell the STM32 a DISARMED
    # vehicle (sysid TARGET_SYSID/1) is present so the screen rests on the
    # pre-flight screen with IDLE_TEXT in the top bar instead of "Waiting for
    # Solo". Never resumed after a real vehicle was lost while armed, so a real
    # link loss still shows "Signal Lost" / "Waiting for Solo".
    idle_on = cfg["IDLE_SCREEN"] == "1"
    idle_text = cfg["IDLE_TEXT"]
    if idle_text == DEFAULTS["IDLE_TEXT"]:
        # Name the mode in the top bar, so it's clear which link is in use.
        if os.path.exists(CAMERA_FLAG):
            idle_text = "OpenIPC 5G ch%s" % cfg.get("CAMERA_CHANNEL", cfg.get("CHANNEL", ""))
    idle_wait = float(cfg["IDLE_AFTER_LOSS_S"])
    idle_mav = MavV1Writer(tsys, 1)
    video_log = os.path.join(cfg.get("LOG_DIR", "/log/solo-openipc"), "wfb_rx-video.log")
    veh_seen_t = None       # last real vehicle HEARTBEAT
    telem_seen_t = 0.0      # last non-heartbeat telemetry frame
    stream_req_t = 0.0      # last REQUEST_DATA_STREAM sent
    veh_armed = False
    # Idle sleep: the fake vehicle also pauses the STM32's own idle power-off.
    # After IDLE_SLEEP_MIN minutes with no real vehicle, no button press and no
    # stick movement, stop faking so the STM32 shows "Waiting for Solo" and its
    # normal power-off countdown runs. Any button or stick movement wakes it.
    sleep_after = float(cfg["IDLE_SLEEP_MIN"]) * 60.0
    active_t = time.time()
    rest = None             # stick positions at the last activity
    held_t = {}             # button id -> time of its last "held 3 s" event
    mode_action = []        # (button id, trigger) to act on
    gimbal_locked = False   # GIMBAL_LOCK button action: last state sent
    # STM32 Fly / Pause button commands (see SOLO_BTN_CMDS)
    solo_btn = []           # (command, param1) to act on
    pause_mapped = any(k[0] == PAUSE_BUTTON for k in mode_actions)
    veh_landed = True       # HEARTBEAT system_status is STANDBY
    takeoff_req = None      # [altitude m, give up at, next send] while taking off
    arm_req_t = 0.0         # when the bridge last asked the autopilot to arm
    brake_follow = False    # Pause asked for Brake: Loiter after BRAKE_TO_LOITER_S
    brake_loiter_at = None
    combo_go = False
    msg_text = ""           # temporary top-bar message
    armed_msg_t = 0.0       # show msg_text until this time
    next_idle = 0.0
    next_shot = 0.0
    # camera (see CAMERA_BUTTON)
    extras = None
    if int(cfg["OSD_EXTRAS_PORT"] or 0):
        extras = ("127.0.0.1", int(cfg["OSD_EXTRAS_PORT"]))
    cam_toggle = False      # camera button clicked
    cam_known = False       # ArduPilot accepted a video command at least once
    cam_rec = False         # ArduPilot camera: recording (from the last accepted command)
    cam_req = None          # (command, until) while waiting for its COMMAND_ACK
    dvr_proc = None         # local DVR subprocess (dvr_rec)
    dvr_start = 0.0
    dvr_next_osd = 0.0
    dvr_auto_arm = cfg["DVR_AUTO_ARM"] == "1"
    dvr_auto_started = False
    dvr_prev_armed = False
    max_power_armed = cfg["CAM_MAX_POWER_ARMED"] == "1"
    pwr_proc = None         # camera.py --max-power
    pwr_prev_armed = False
    tlog_fp = None          # active Mission Planner .tlog file
    tlog_last = 0.0
    tlog_flush = 0.0
    next_cam_tx = 0.0
    next_extras = 0.0
    # zoom wheel (see MAV_CMD_SET_CAMERA_ZOOM)
    inputs = InputClient(int(cfg["INPUT_PORT"])) if cfg["ZOOM_WHEEL"] == "1" else None
    zoom_rev = cfg["ZOOM_REVERSE"] == "1"
    zoom_sent = None        # last zoom % sent (None: send the wheel's position again)
    next_zoom_tx = 0.0
    zoom_refused = False
    # HDMI settings menu (see MENU_STICK_HZ)
    menu_open = False
    menu_go = False         # MENU_BUTTON long-held: open or close
    presets_down = set()    # preset buttons pressed now
    menu_close = None       # why to close it now
    menu_t0 = 0.0           # opened at
    menu_alive_t = 0.0      # last "alive" from menu.py
    menu_input_t = 0.0      # last stick / button use in the menu
    next_menu_stick = 0.0
    menu_mid = None         # throttle / yaw when the menu opened

    def menu_send(text):
        try:
            out_sock.sendto(text, menu_dst)
        except socket.error:
            pass

    while True:
        now = time.time()
        if tlog_fp is not None and now - tlog_last > 30.0:
            try:
                tlog_fp.flush()
                tlog_fp.close()
            except IOError:
                pass
            tlog_fp = None
            log("tlog closed (vehicle idle)")
        buttons.connect(now)
        if buttons.sock and not labelled:
            buttons.set_label(4, cfg["BUTTON_LABEL_A"])
            buttons.set_label(5, cfg["BUTTON_LABEL_B"])
            labelled = True
        if not buttons.sock:
            labelled = False
        if inputs:
            inputs.connect(now)

        rlist = [rc_sock, down_sock, scr_sock]
        if menu_ctl:
            rlist.append(menu_ctl)
        if buttons.sock:
            rlist.append(buttons.sock)
        if inputs and inputs.sock:
            rlist.append(inputs.sock)
        timeout = max(0.0, min(next_tx, next_hb, next_stat) - now)
        try:
            ready = select.select(rlist, [], [], timeout)[0]
        except select.error, e:
            if e.args[0] == errno.EINTR:
                continue
            raise

        for s in ready:
            if s is rc_sock:
                d = None
                n_q = 0
                while True:
                    try:
                        nd = rc_sock.recv(256)
                    except socket.error, e:
                        if e.args[0] in (errno.EAGAIN, errno.EWOULDBLOCK):
                            break
                        raise
                    n_q += 1
                    if len(nd) == 26:
                        d = nd
                        st["rc_in"] += 1
                    else:
                        st["rc_bad"] += 1
                if n_q > 1:
                    # stale frames skipped: the loop had fallen behind the STM32
                    st["rc_skip"] = st.get("rc_skip", 0) + n_q - 1
                    st["rc_skip_max"] = max(st.get("rc_skip_max", 0), n_q - 1)
                if d is not None:
                    raw = struct.unpack("<8H", d[10:26])
                    raw_t = time.time()
                    rc_fresh = True     # send it now, not at the next 50 Hz tick
                    if rest is None:
                        rest = raw[:4]
                    elif max(abs(raw[i] - rest[i]) for i in range(4)) > 50:
                        rest = raw[:4]
                        active_t = raw_t
                    if menu_open:
                        if menu_mid is None:
                            menu_mid = (raw[0], raw[3])
                        if abs(raw[0] - 1500) > MENU_LEFT_CLOSE and abs(raw[0] - menu_mid[0]) > 50 or \
                                abs(raw[3] - 1500) > MENU_LEFT_CLOSE and abs(raw[3] - menu_mid[1]) > 50:
                            menu_close = "left stick"
                        elif raw_t >= next_menu_stick:
                            next_menu_stick = raw_t + 1.0 / MENU_STICK_HZ
                            menu_send("stick %d %d %d %d" % (raw[1], raw[2], raw[0], raw[3]))
                            if abs(raw[1] - 1500) > 150 or abs(raw[2] - 1500) > 150:
                                menu_input_t = raw_t
            elif s is down_sock:
                d = down_sock.recv(4096)
                st["down_dgrams"] += 1
                for dst in gcs_fwd:
                    out_sock.sendto(d, dst)
                # Always parse: the armed state guards settings mode even with
                # the screen telemetry off.
                pairs, passed = stream.feed_both(d)
                frames = [p[0] for p in pairs]      # v1, to read; "passed" goes to log and screen
                if frames and (veh_seen_t is not None or any(ord(x[3]) == tsys for x in frames)):
                    tnow = time.time()
                    if tlog_fp is None:
                        tdir = cfg["TLOG_DIR"]
                        if not os.path.isdir(tdir):
                            os.makedirs(tdir)
                        tname = time.strftime("FLIGHT_%Y%m%d_%H%M%S")
                        tpath = os.path.join(tdir, tname + ".tlog")
                        tidx = 1
                        while os.path.exists(tpath):
                            tpath = os.path.join(tdir, "%s_%d.tlog" % (tname, tidx))
                            tidx += 1
                        try:
                            tlog_fp = BgFile(tpath)
                            tlog_flush = tnow
                            log("tlog started: %s" % tpath)
                        except IOError, e:
                            log("tlog open failed: %s" % e)
                            tlog_fp = None
                    if tlog_fp is not None:
                        hdr_ts = struct.pack(">Q", int(tnow * 1000000))
                        for fr_t in passed:
                            tlog_fp.write(hdr_ts + fr_t)
                        tlog_last = tnow
                        if tnow - tlog_flush >= 1.0:
                            tlog_fp.flush()
                            tlog_flush = tnow
                if poslog is not None:
                    for f in frames:
                        if ord(f[5]) in (0, 24, 33):
                            try:
                                poslog.feed(ord(f[3]), ord(f[5]), f[6:6 + ord(f[1])])
                            except Exception, e:
                                log("last position off: %s" % e)
                                poslog = None
                                break
                for f in frames:
                    # v1: fe len seq sys comp msgid | heartbeat payload:
                    # custom_mode(4) type autopilot base_mode ...
                    if ord(f[5]) == 0 and ord(f[3]) == tsys and len(f) >= 17 \
                            and ord(f[10]) != 6:
                        now_hb = time.time()
                        reappeared = veh_seen_t is None or now_hb - veh_seen_t > 5.0
                        veh_seen_t = now_hb
                        veh_armed = bool(ord(f[12]) & 0x80)
                        veh_landed = ord(f[13]) == MAV_STATE_STANDBY
                        veh_mode = struct.unpack("<I", f[6:10])[0]
                        is_plane = (ord(f[10]) == 1)
                        if is_plane != veh_is_plane:
                            veh_is_plane = is_plane
                            mode_actions = plane_actions if veh_is_plane else copter_actions
                            pause_mapped = any(k[0] == PAUSE_BUTTON for k in mode_actions)
                            triggers = ButtonTriggers(mode_actions)
                            log("vehicle type: %s" % ("ArduPlane" if veh_is_plane else "ArduCopter"))
                        if reappeared or (now_hb - telem_seen_t > 5.0 and now_hb - stream_req_t > 5.0):
                            out_sock.sendto(writer.request_data_stream(tsys, tcomp), uplink)
                            stream_req_t = now_hb
                    elif ord(f[3]) == tsys and ord(f[5]) in (1, 24, 30, 33, 74):
                        telem_seen_t = time.time()
                    # COMMAND_ACK for a Fly-hold arm or takeoff
                    elif ord(f[5]) == 77 and len(f) >= 11 and \
                            struct.unpack("<H", f[6:8])[0] == MAV_CMD_COMPONENT_ARM_DISARM and \
                            time.time() - arm_req_t < 3.0:
                        arm_req_t = 0.0
                        if ord(f[8]) != 0:
                            log("Fly hold: arming refused (COMMAND_ACK %d)" % ord(f[8]))
                            msg_text = "Arming refused"
                            armed_msg_t = time.time() + 5.0
                            next_shot = time.time()
                    elif ord(f[5]) == 77 and len(f) >= 11 and takeoff_req and \
                            struct.unpack("<H", f[6:8])[0] == MAV_CMD_NAV_TAKEOFF:
                        if ord(f[8]) == 0:
                            log("Fly hold: taking off to %.1f m" % takeoff_req[0])
                            msg_text = "Taking off"
                        else:
                            log("Fly hold: takeoff refused (COMMAND_ACK %d)" % ord(f[8]))
                            msg_text = "Takeoff refused"
                        armed_msg_t = time.time() + 4.0
                        next_shot = time.time()
                        takeoff_req = None
                    # COMMAND_ACK for a mode button's DO_SET_MODE
                    elif ord(f[5]) == 77 and len(f) >= 11 and mode_req and \
                            struct.unpack("<H", f[6:8])[0] == MAV_CMD_DO_SET_MODE:
                        if ord(f[8]) not in (0, 5):     # 5 = in progress
                            log("mode %s refused (COMMAND_ACK %d)" % (mode_req[1], ord(f[8])))
                            msg_text = "%s refused" % mode_req[1].replace("_", " ")
                            armed_msg_t = time.time() + 5.0
                            next_shot = time.time()
                            mode_req = None
                    # COMMAND_ACK for a camera button's video start / stop
                    elif ord(f[5]) == 77 and len(f) >= 11 and cam_req and \
                            struct.unpack("<H", f[6:8])[0] == cam_req[0]:
                        res = ord(f[8])
                        start = cam_req[0] == MAV_CMD_VIDEO_START_CAPTURE
                        if res == 0:
                            cam_known = True
                            cam_rec = start
                            log("camera: recording %s" % ("started" if start else "stopped"))
                            msg_text = "Recording" if start else "Recording stopped"
                        else:
                            log("camera: video %s refused (COMMAND_ACK %d)"
                                % ("start" if start else "stop", res))
                            msg_text = "No camera" if res == 3 else "Camera refused"
                        armed_msg_t = time.time() + 3.0
                        next_shot = time.time()
                        cam_req = None
                    elif ord(f[5]) == 77 and len(f) >= 11 and \
                            struct.unpack("<H", f[6:8])[0] == MAV_CMD_SET_CAMERA_ZOOM:
                        if ord(f[8]) != 0 and not zoom_refused:
                            zoom_refused = True     # say it once, not on every wheel move
                            log("camera: zoom refused (COMMAND_ACK %d)" % ord(f[8]))
                            msg_text = "No zoom camera" if ord(f[8]) == 3 else "Zoom refused"
                            armed_msg_t = time.time() + 3.0
                            next_shot = time.time()
                        elif ord(f[8]) == 0:
                            zoom_refused = False
                if screen_on and passed:
                    link_seq = send_link_packets(scr_sock, screen, passed, link_seq)
                    st["screen_tx"] += len(passed)
            elif s is scr_sock:
                d = scr_sock.recv(4096)
                # MAVLink from the STM32 itself (e.g. arm request on a Fly hold);
                # pass it up only when a real vehicle is present, never while
                # the idle screen is faking one.
                if veh_seen_t is not None and time.time() - veh_seen_t < 3.0:
                    keep = []
                    for fr, fr_on in stm_stream.feed_both(d)[0]:
                        mid = ord(fr[5])
                        cl = command_long_info(fr)
                        if mode_cmds and (mid == 11 or (cl and cl[0] == MAV_CMD_DO_SET_MODE)):
                            # The mode buttons are ours (MODE_BUTTONS): drop the
                            # STM32's own mode changes (SET_MODE, DO_SET_MODE) so
                            # one press can't send two different modes.
                            st["stm32_mode_dropped"] = st.get("stm32_mode_dropped", 0) + 1
                            log("dropped the STM32's own mode change (msg %d)" % mid)
                        elif cl and cl[0] in SOLO_BTN_CMDS:
                            solo_btn.append((cl[0], cl[1]))      # acted on below
                            st["stm32_btn"] = st.get("stm32_btn", 0) + 1
                        elif cl and cl[2] == MAV_COMP_ID_SYSTEM_CONTROL:
                            # arm / disarm, and the kill switch's force disarm
                            # (param2 21196): for the autopilot, not a companion
                            log("STM32 command %d (param1 %g) -> autopilot" % (cl[0], cl[1]))
                            keep.append(retarget_command_long(fr, tcomp))
                        else:
                            keep.append(fr_on)
                    d = "".join(keep)
                    if d:
                        out_sock.sendto(d, uplink)
                        st["stm32_up"] += 1
                else:
                    st["stm32_up_dropped"] = st.get("stm32_up_dropped", 0) + 1
            elif inputs and s is inputs.sock:
                inputs.read()
            elif s is menu_ctl:
                d = menu_ctl.recv(256)
                if d.startswith("alive"):
                    menu_alive_t = time.time()
                    if d != "alive":
                        menu_input_t = menu_alive_t     # a calibration runs: not idle
                elif d.startswith("close") and menu_open:
                    menu_close = "menu"
            elif s is buttons.sock:
                for bid, ev, mask in buttons.read():
                    active_t = time.time()
                    if bid in SETTINGS_BUTTONS:
                        if ev == EV_PRESS:
                            presets_down.add(bid)
                        elif ev in EV_RELEASES:
                            presets_down.discard(bid)
                    if menu_on and bid == menu_btn:
                        # Long hold opens / closes the menu (a click or a short hold
                        # is the STM32's gimbal preset); not when the other preset is
                        # held too, which is the settings-mode combo.
                        if ev == EV_HELD and not (presets_down - set([menu_btn])):
                            menu_go = True
                        elif ev == EV_CLICK_RELEASE and menu_open:
                            menu_go = True
                    if bid in SETTINGS_BUTTONS and ev == EV_HOLD_RELEASE and not menu_open:
                        # the STM32 saved the camera angle as this preset
                        log("preset %d saved" % (1 + SETTINGS_BUTTONS.index(bid)))
                        msg_text = "Preset %d saved" % (1 + SETTINGS_BUTTONS.index(bid))
                        armed_msg_t = active_t + 3.0
                        next_shot = active_t
                    if menu_open:
                        # Pause is Save in the menu (Jon, 2026-12-08); the menu is only open
                        # while disarmed, and Fly / Home still close it at once.
                        if bid in FLIGHT_BUTTONS and bid != PAUSE_BUTTON and ev == EV_PRESS:
                            menu_close = "flight button"
                        elif bid != menu_btn:
                            menu_send("btn %d %d" % (bid, ev))
                            menu_input_t = active_t
                            if bid not in FLIGHT_BUTTONS and bid not in SETTINGS_BUTTONS \
                                    and bid not in AB_BUTTONS:
                                continue    # camera: no recording toggle while in the menu
                    if bid == CAMERA_BUTTON and not (menu_open and bid == menu_btn):
                        log("button %d event %d" % (bid, ev))
                        if ev == EV_CLICK_RELEASE:
                            cam_toggle = True
                    if bid in SETTINGS_BUTTONS:
                        log("button %d event %d" % (bid, ev))
                        if ev == EV_HELD:
                            held_t[bid] = active_t
                            ts = [held_t.get(b) for b in SETTINGS_BUTTONS]
                            if None not in ts and max(ts) - min(ts) <= SETTINGS_PAIR_S:
                                combo_go = True
                                held_t.clear()   # one action per hold
                    fired = triggers.event(bid, ev, active_t)
                    if menu_open and (bid in AB_BUTTONS or bid == PAUSE_BUTTON):
                        fired = []          # A / B / Pause work the menu, not flight modes
                    for key in fired:
                        mode_action.append(key)

        now = time.time()
        if tlog_fp is not None and now - tlog_last > 30.0:
            try:
                tlog_fp.flush()
                tlog_fp.close()
            except IOError:
                pass
            tlog_fp = None
            log("tlog closed (vehicle idle)")
        # HDMI settings menu: open / close (see MENU_STICK_HZ)
        if menu_go:
            menu_go = False
            if os.path.exists(OSD_DISABLE_FLAG):
                try:
                    os.unlink(OSD_DISABLE_FLAG)
                    log("osd enabled by menu button")
                except OSError:
                    pass
            if menu_open:
                menu_close = "button"
            elif veh_armed:
                log("menu button while armed: menu refused")
                msg_text = "ARMED: no menu"
                armed_msg_t = now + 5.0
                next_shot = now
            elif os.path.exists(SETTINGS_FLAG):
                msg_text = "Settings mode"
                armed_msg_t = now + 3.0
                next_shot = now
            else:
                menu_open = True
                menu_t0 = menu_input_t = menu_alive_t = now
                menu_mid = (raw[0], raw[3]) if raw is not None else None
                st["menu"] = 1
                menu_send("open")
                log("settings menu open")
        if menu_open and menu_close is None:
            if veh_armed:
                menu_close = "armed"
            elif os.path.exists(SETTINGS_FLAG):
                menu_close = "settings mode"
            elif now - menu_alive_t > MENU_ALIVE_S:
                menu_close = "menu.py not answering"
            elif now - menu_input_t > float(cfg["MENU_IDLE_S"]):
                menu_close = "idle"
        if menu_close is not None:
            if menu_open:
                menu_open = False
                st["menu"] = 0
                menu_send("close %s" % menu_close)
                log("settings menu closed (%s)" % menu_close)
            menu_close = None
        # Flight mode buttons
        while mode_action:
            bid, trig = mode_action.pop(0)
            act = mode_actions.get((bid, trig))
            if act is None:
                continue
            if act[0] == "slot":
                mapper.mode_slot = act[1]
                st["mode_slot"] = act[1]
                log("button %d %s -> mode slot %d" % (bid, trig, act[1]))
                continue
            if act[0] == "aux":
                aux = AUX_ACTIONS[act[1]]
                if aux[0] == "rc":
                    mapper.btn_ch[aux[1]] = aux[2]
                    log("button %d %s -> %s" % (bid, trig, act[1]))
                    msg_text = aux[3]
                elif veh_seen_t is None or now - veh_seen_t > 3.0:
                    log("button %d %s -> %s: no vehicle" % (bid, trig, act[1]))
                    msg_text = "No vehicle"
                else:
                    log("button %d %s -> %s" % (bid, trig, act[1]))
                    if aux[0] == "gimbal":
                        gimbal_locked = not gimbal_locked
                        # param7 MAV_MOUNT_MODE: 0 retract, 3 RC targeting
                        fr = writer.command_long(tsys, tcomp, MAV_CMD_DO_MOUNT_CONTROL, 0.0, 0.0,
                                                 0.0 if gimbal_locked else 3.0)
                        msg_text = "Gimbal locked" if gimbal_locked else "Gimbal unlocked"
                    else:
                        fr = writer.command_long(tsys, tcomp, aux[1], aux[2], aux[3])
                        msg_text = aux[4]
                    out_sock.sendto(fr, uplink)
                armed_msg_t = now + 3.0
                next_shot = now
                continue
            if veh_seen_t is None or now - veh_seen_t > 3.0:
                log("button %d %s -> %s: no vehicle" % (bid, trig, act[2]))
                msg_text = "No vehicle"
            else:
                log("button %d %s -> %s" % (bid, trig, act[2]))
                mode_req = (act[1], act[2], now + MODE_SEND_S)
                next_mode_tx = now
                # Pause as on the stock Solo: Brake, then Loiter after BRAKE_TO_LOITER_S
                brake_follow = bid == PAUSE_BUTTON and act[2] == "BRAKE"
                brake_loiter_at = None
                msg_text = act[2].replace("_", " ")
                st["mode_req"] = act[2]
            armed_msg_t = now + 3.0
            next_shot = now
        # STM32 Fly / Pause button commands (see SOLO_BTN_CMDS)
        while solo_btn:
            cmd, p1 = solo_btn.pop(0)
            if cmd == MAV_CMD_SOLO_BTN_FLY_HOLD:
                takeoff_req = None
                if not veh_armed:
                    log("Fly hold: arm")
                    out_sock.sendto(writer.command_long(tsys, tcomp, MAV_CMD_COMPONENT_ARM_DISARM,
                                                        1.0), uplink)
                    arm_req_t = now
                    msg_text = "Arming"
                elif veh_is_plane:
                    log("Fly hold (plane): already armed")
                    msg_text = "Already armed"
                elif veh_landed:
                    alt = p1 if 0.5 <= p1 <= 30.0 else TAKEOFF_ALT_M
                    log("Fly hold: take off (Loiter, %.1f m)" % alt)
                    takeoff_req = [alt, now + TAKEOFF_WAIT_S, now]
                    if veh_mode != COPTER_MODE_NUMS["LOITER"]:
                        mode_req = (COPTER_MODE_NUMS["LOITER"], "LOITER", now + MODE_SEND_S)
                        next_mode_tx = now
                    msg_text = "Take off"
                else:
                    # in the air: land in place, as on the stock Solo (Jon, 2026-12-08)
                    log("Fly hold: land")
                    mode_req = (COPTER_MODE_NUMS["LAND"], "LAND", now + MODE_SEND_S)
                    next_mode_tx = now
                    msg_text = "LAND"
            elif cmd == MAV_CMD_SOLO_BTN_FLY_CLICK:
                if veh_is_plane:
                    mode_req = (PLANE_MODE_NUMS["LOITER"], "LOITER", now + MODE_SEND_S)
                else:
                    mode_req = (COPTER_MODE_NUMS["LOITER"], "LOITER", now + MODE_SEND_S)
                next_mode_tx = now
                msg_text = "LOITER"
            elif cmd == MAV_CMD_SOLO_BTN_PAUSE_CLICK and not pause_mapped:
                if veh_is_plane:
                    mode_req = (PLANE_MODE_NUMS["LOITER"], "LOITER", now + MODE_SEND_S)
                    next_mode_tx = now
                    brake_follow = False
                    msg_text = "LOITER"
                else:
                    mode_req = (COPTER_MODE_NUMS["BRAKE"], "BRAKE", now + MODE_SEND_S)
                    next_mode_tx = now
                    brake_follow = True
                    brake_loiter_at = None
                    msg_text = "BRAKE"
            else:
                continue    # MODE_BUTTONS already acted on this press
            armed_msg_t = now + 3.0
            next_shot = now
        # Pause: once the vehicle is in Brake, Loiter BRAKE_TO_LOITER_S later (stock
        # ArduCopter's Solo pause does the same); dropped if the mode changes meanwhile
        if brake_follow:
            if veh_mode == COPTER_MODE_NUMS["BRAKE"]:
                if brake_loiter_at is None:
                    brake_loiter_at = now + BRAKE_TO_LOITER_S
                elif now >= brake_loiter_at and not mode_req:
                    log("Pause: Brake -> Loiter")
                    mode_req = (COPTER_MODE_NUMS["LOITER"], "LOITER", now + MODE_SEND_S)
                    next_mode_tx = now
                    brake_follow = False
            elif not mode_req or mode_req[0] != COPTER_MODE_NUMS["BRAKE"]:
                brake_follow = False        # refused, or another mode was chosen
        # Fly-hold takeoff: once in Loiter, send NAV_TAKEOFF until it's acked
        if takeoff_req:
            if not veh_armed or not veh_landed:
                takeoff_req = None          # disarmed meanwhile, or already climbing
            elif now >= takeoff_req[1]:
                log("Fly hold: takeoff not accepted in time")
                msg_text = "Takeoff failed"
                armed_msg_t = now + 4.0
                next_shot = now
                takeoff_req = None
            elif veh_mode == COPTER_MODE_NUMS["LOITER"] and now >= takeoff_req[2]:
                takeoff_req[2] = now + 0.5
                out_sock.sendto(writer.command_long(tsys, tcomp, MAV_CMD_NAV_TAKEOFF, 0.0,
                                                    0.0, takeoff_req[0]), uplink)
        if mode_req:
            if veh_mode == mode_req[0] and next_mode_tx > 0 and now - (mode_req[2] - MODE_SEND_S) > 0.2:
                log("vehicle in %s" % mode_req[1])
                mode_req = None
            elif now >= mode_req[2]:
                log("mode %s: vehicle did not switch" % mode_req[1])
                msg_text = "%s failed" % mode_req[1].replace("_", " ")
                armed_msg_t = now + 5.0
                next_shot = now
                mode_req = None
            elif now >= next_mode_tx:
                next_mode_tx = now + 0.25
                # param1 = MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, param2 = custom_mode
                out_sock.sendto(writer.command_long(tsys, tcomp, MAV_CMD_DO_SET_MODE, 1.0,
                                                    float(mode_req[0])), uplink)
        # Camera button & auto-arm DVR: start / stop recording (DVR in camera mode, else ArduPilot)
        dvr_want = None
        if dvr_auto_arm and os.path.exists(CAMERA_FLAG):
            if veh_armed and not dvr_prev_armed:
                if dvr_proc is None or dvr_proc.poll() is not None:
                    dvr_want = "start"
                    dvr_auto_started = True
            elif not veh_armed and dvr_prev_armed:
                if dvr_auto_started and dvr_proc is not None and dvr_proc.poll() is None:
                    dvr_want = "stop"
                dvr_auto_started = False
        dvr_prev_armed = veh_armed
        # CAM_MAX_POWER_ARMED: the camera goes to full power at each arming and is never turned
        # down here (its own setting returns when it restarts), so a crashed camera is easier to
        # find. A separate process: nothing here waits for the camera.
        if max_power_armed and veh_armed and not pwr_prev_armed and os.path.exists(CAMERA_FLAG):
            if pwr_proc is None or pwr_proc.poll() is not None:
                try:
                    plog = open(os.path.join(os.path.dirname(cfg["DVR_DIR"]), "camera-power.log"), "a")
                    pwr_proc = subprocess.Popen(
                        ["nice", "-n", "10", sys.executable, "/opt/solo-openipc/bin/camera.py", "--max-power"],
                        stdout=plog, stderr=plog, close_fds=True)
                    plog.close()
                    log("armed: camera to full power")
                except (OSError, IOError), e:
                    log("camera full power: %s" % e)
        pwr_prev_armed = veh_armed
        if cam_toggle:
            cam_toggle = False
            if os.path.exists(CAMERA_FLAG):
                dvr_auto_started = False
                dvr_want = "stop" if (dvr_proc is not None and dvr_proc.poll() is None) else "start"
            elif veh_seen_t is None or now - veh_seen_t > 3.0:
                log("camera button: no vehicle")
                msg_text = "No vehicle"
            else:
                cmd = MAV_CMD_VIDEO_STOP_CAPTURE if cam_rec else MAV_CMD_VIDEO_START_CAPTURE
                log("camera button: video %s" % ("stop" if cam_rec else "start"))
                cam_req = (cmd, now + CAM_WAIT_S)
                next_cam_tx = now
                msg_text = "Stopping" if cam_rec else "Starting recording"
            armed_msg_t = now + 3.0
            next_shot = now
        if dvr_want == "stop" and dvr_proc is not None and dvr_proc.poll() is None:
            dvr_proc.terminate()
            try:
                dvr_proc.wait()
            except Exception:
                pass
            dvr_proc = None
            log("dvr stopped")
            msg_text = "DVR stopped"
            armed_msg_t = now + 3.0
            next_shot = now
            if extras:
                out_sock.sendto("rec=0;res=DVR", extras)
        elif dvr_want == "start":
            if not os.path.exists("/var/run/solo-openipc-video.run"):
                log("dvr: video not running")
                msg_text = "No video"
            else:
                ddir = cfg["DVR_DIR"]
                if not os.path.isdir(ddir):
                    os.makedirs(ddir)
                base_name = time.strftime("REC_%Y%m%d_%H%M%S")
                out_path = os.path.join(ddir, base_name + ".ts")
                idx = 1
                while os.path.exists(out_path):
                    out_path = os.path.join(ddir, "%s_%d.ts" % (base_name, idx))
                    idx += 1
                try:
                    devnull = open(os.devnull, "w")
                    dvr_proc = subprocess.Popen(
                        ["/opt/solo-openipc/bin/dvr_rec", "--port", cfg["DVR_PORT"], "--out", out_path],
                        stdout=devnull, stderr=devnull, close_fds=True)
                    devnull.close()
                    dvr_start = now
                    dvr_next_osd = now
                    log("dvr started: %s" % out_path)
                    msg_text = "DVR recording"
                except OSError, e:
                    log("dvr start failed: %s" % e)
                    msg_text = "DVR failed"
            armed_msg_t = now + 3.0
            next_shot = now
        if dvr_proc is not None:
            if dvr_proc.poll() is not None:
                dvr_proc = None
                if extras:
                    out_sock.sendto("rec=0;res=DVR", extras)
            elif extras and now >= dvr_next_osd:
                dvr_next_osd = now + 1.0
                out_sock.sendto("rec=1;secs=%d" % max(1, int(now - dvr_start)), extras)
        if cam_req:
            if now >= cam_req[1]:
                log("camera: no answer to the video command")
                msg_text = "Camera not answering"
                armed_msg_t = now + 3.0
                next_shot = now
                cam_req = None
            elif now >= next_cam_tx:
                next_cam_tx = now + 0.5
                # START: param1 stream id 0 (all), param2 status frequency 0; STOP: param1 0
                out_sock.sendto(writer.command_long(tsys, tcomp, cam_req[0], 0.0, 0.0), uplink)
        # Zoom wheel: its position is the zoom (SIYI through ArduPilot)
        if inputs and inputs.wheel is not None:
            veh_here = veh_seen_t is not None and now - veh_seen_t < 3.0
            if not veh_here or menu_open:
                zoom_sent = None    # re-send the wheel's position once it applies again
            elif now >= next_zoom_tx:
                pct = int(round(inputs.wheel / 10.0))
                if zoom_rev:
                    pct = 100 - pct
                if zoom_sent is None or abs(pct - zoom_sent) >= ZOOM_STEP_PCT or \
                        (pct in (0, 100) and pct != zoom_sent):
                    next_zoom_tx = now + ZOOM_TX_S
                    if zoom_sent is None:
                        log("zoom wheel %d -> zoom %d%%" % (inputs.wheel, pct))
                    else:
                        msg_text = "Zoom %d%%" % pct
                        armed_msg_t = now + 2.0
                        next_shot = now
                    zoom_sent = pct
                    st["zoom"] = pct
                    out_sock.sendto(writer.command_long(tsys, tcomp, MAV_CMD_SET_CAMERA_ZOOM,
                                                        float(ZOOM_TYPE_RANGE), float(pct)), uplink)
        if extras and now >= next_extras:
            next_extras = now + 1.0
            if cam_known:
                out_sock.sendto("rec=%d;res=" % cam_rec, extras)
        if combo_go and veh_armed:
            # Never pause the stick link while armed. veh_armed is the last
            # known state, so a link loss in flight still counts as armed.
            combo_go = False
            log("Preset 1 + Preset 2 held while armed: settings mode refused")
            msg_text = "ARMED: no settings"
            armed_msg_t = now + 5.0
            next_shot = now
        if combo_go:
            combo_go = False
            log("Preset 1 + Preset 2 held: toggling settings mode")
            try:
                devnull = open(os.devnull, "w")
                children.append(subprocess.Popen(SETTINGS_CMD, stdout=devnull,
                                                 stderr=devnull, close_fds=True))
                devnull.close()
            except OSError, e:
                log("settings toggle failed: %s" % e)
            next_shot = now + 2.0   # let the script write the new top-bar text
        # An override goes out as soon as a new stick frame arrives (saves up to one
        # tick, ~10 ms on average), at most RC_RATE_HZ / 0.6; the tick still
        # repeats the last frame if the STM32 goes quiet.
        if c_sender:
            # bin/rc_tx sends the sticks; it only needs to know what they are made of.
            # Sent on every change and twice a second (rc_tx may have restarted).
            plan = "P %d %d %d %d %d %d %d %d %s" % (
                tsys, tcomp, writer.sysid, writer.compid, int(stale * 1000), int(rate),
                mapper.lo, mapper.hi, " ".join(mapper.plan(menu_open)))
            if plan != plan_sent or now >= next_plan:
                out_sock.sendto(plan, rc_ctl)
                plan_sent = plan
                next_plan = now + 0.5
                if raw is not None:     # for the status page (rc_tx has its own status file)
                    st["last_ch"] = mapper.channels(raw[:1] + (1500, 1500) + raw[3:] if menu_open else raw)
                st["sender"] = "rc_tx"
            rc_fresh = False
            # next_tx sets the select timeout; left in the past it spun the loop at 90 %
            # CPU (nice -10), starving the HDMI overlay (2026-12-18).
            next_tx = next_plan
        elif now >= next_tx or (rc_fresh and now - last_ovr_t >= 0.6 * period):
            rc_fresh = False
            last_ovr_t = now
            next_tx = now + period
            if raw is not None and now - raw_t <= stale:
                if menu_open:
                    # The right stick works the menu: hold roll / pitch centred.
                    # Only ever disarmed; the menu closes on the first armed heartbeat.
                    ch = mapper.channels(raw[:1] + (1500, 1500) + raw[3:])
                else:
                    ch = mapper.channels(raw)
                out_sock.sendto(writer.rc_override(tsys, tcomp, ch), uplink)
                st["ovr_tx"] += 1
                st["last_ch"] = ch
            else:
                st["stale"] += 1
        if screen_on and idle_on and now >= next_idle:
            next_idle = now + 1.0
            if veh_seen_t is None:
                idle = True
            else:
                idle = not veh_armed and now - veh_seen_t > idle_wait
                if now - veh_seen_t < 3.0:
                    active_t = now      # a live vehicle counts as activity
            if os.path.exists(CAMERA_FLAG) and video_alive(video_log, now):
                active_t = now          # a live camera video link counts as activity
            asleep = sleep_after > 0 and now - active_t > sleep_after
            if idle and asleep:
                idle = False
            st["idle_sleep"] = 1 if asleep else 0
            st["idle_screen"] = 1 if idle else 0
            if idle:
                # disarmed quad, ArduPilot, STABILIZE, STANDBY; battery unknown (0xffff mV:
                # the screen hides the voltage, 0 would show 0.0V);
                # EKF flags good so it doesn't sit on "Searching for GPS"
                f = [idle_mav.frame(0, 50, struct.pack("<IBBBBB", 0, 2, 3, 1, 3, 3)),
                     idle_mav.frame(1, 124, struct.pack("<IIIHHhHHHHHHb",
                                    0, 0, 0, 0, 0xffff, -1, 0, 0, 0, 0, 0, 0, -1)),
                     idle_mav.frame(193, 71, struct.pack("<fffffH",
                                    0, 0, 0, 0, 0, 0x3ff))]
                link_seq = send_link_packets(scr_sock, screen, f, link_seq)
        if now >= next_shot and buttons.sock:
            next_shot = now + 5.0
            shot = idle_text
            try:
                shot = open(SHOT_FILE).read().strip() or idle_text
                active_t = now      # settings mode: keep the idle screen awake
            except IOError:
                pass
            if now < armed_msg_t and msg_text:
                shot = msg_text
                next_shot = armed_msg_t
            buttons.set_shot(shot)
        if now >= next_hb:
            next_hb = now + 1.0
            out_sock.sendto(writer.heartbeat(), uplink)
            st["hb_tx"] += 1
        if now >= next_stat:
            next_stat = now + 1.0
            children = [c for c in children if c.poll() is None]
            st["v1"] = stream.v1
            st["v2_conv"] = stream.v2_converted
            st["v2_drop"] = stream.v2_dropped
            st["rc_age_ms"] = int((now - raw_t) * 1000) if raw is not None else -1
            st["buttons"] = 1 if buttons.sock else 0
            st["veh_armed"] = 1 if veh_armed else 0
            try:
                f = open(STATUS_FILE + ".tmp", "w")
                for k in sorted(st):
                    f.write("%s=%s\n" % (k, str(st[k]).replace(" ", "")))
                f.close()
                os.rename(STATUS_FILE + ".tmp", STATUS_FILE)
            except IOError:
                pass


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
