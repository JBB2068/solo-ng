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
#     STM32, which only accepts v1 / 0xFE). v2 frames are converted to v1 when
#     the message id is < 256 and known to the stock pymavlink dialect.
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
    "TLOG_DIR": "/log/solo-openipc/tlog",
    "RC_RATE_HZ": "50",
    "RC_STALE_MS": "300",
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
    "FEC_ADAPT": "1",
    "FEC_LEVELS": "8/9 8/10 8/12 8/14",
    "FEC_START": "8/12",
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

# Hold A + B to go back to stock SoloLink (solo-ng-mode.sh). The Solo is asked
# first over the radio link: COMMAND_LONG MAV_CMD_USER_1 (31010), param1 = 1,
# which the Solo's mav_serial.py answers with COMMAND_ACK (0 = accepted, then
# it switches; anything else = refused, e.g. armed). Only an accepted answer,
# or a link that is already dead with the vehicle last seen disarmed, switches
# the controller. Also: back to stock by itself when the Solo-NG link has been
# silent for SWITCH_FALLBACK_S with the vehicle disarmed.
SWITCH_BUTTONS = (BUTTON_IDS["a"], BUTTON_IDS["b"])
MODE_FLAG = "/var/run/solo-openipc-ng"        # solo-ng-mode.sh: in Solo-NG mode
# Solo-NG with an OpenIPC camera, no Solo (VEHICLE=camera): no A + B switch, no
# fallback to stock, no adaptive FEC (those talk to the Solo). Vehicle changes are
# made on the settings page.
CAMERA_FLAG = "/var/run/solo-openipc-camera"
SETTINGS_FLAG = "/var/run/solo-openipc-settings"
OSD_DISABLE_FLAG = "/var/run/solo-openipc-osd.disable"
MODE_STOCK_CMD = ["sh", "/opt/solo-openipc/solo-ng-mode.sh", "stock"]
MAV_CMD_SOLO_NG = 31010                       # MAV_CMD_USER_1
SOLO_COMPID = 191                             # the Solo's companion computer
SWITCH_WAIT_S = 8.0                           # how long to ask before giving up

# Camera button (a click): start / stop recording, like the stock Solo.
#   GoPro in the 3DR gimbal: the gimbal (compid 154) sends GOPRO_HEARTBEAT (#215:
#   status, capture_mode, flags bit 0 = recording); GOPRO_SET_REQUEST (#218)
#   SHUTTER 1/0 starts / stops a video (in photo mode 1 takes a picture).
#   Otherwise ArduPilot's camera (e.g. SIYI via MNT1_TYPE 8 / CAM1_TYPE 4):
#   MAV_CMD_VIDEO_START_CAPTURE / STOP_CAPTURE, state from the COMMAND_ACK.
# The state goes to the HDMI OSD as "rec=0|1;res=..." text on OSD_EXTRAS_PORT.
CAMERA_BUTTON = BUTTON_IDS["camera"]
MSG_GOPRO_HEARTBEAT = 215
MSG_GOPRO_SET_RESPONSE = 219
GIMBAL_COMPID = 154
GOPRO_CMD_SHUTTER = 2
GOPRO_CONNECTED = 2
GOPRO_FRESH_S = 3.0
MAV_CMD_VIDEO_START_CAPTURE = 2500
MAV_CMD_VIDEO_STOP_CAPTURE = 2501
CAM_WAIT_S = 2.5          # resend the camera command until the ACK, this long

# Zoom wheel (ZOOM_WHEEL=1): the thumbwheel between Preset 1 and Preset 2 (the STM32's
# "gimbal rate" input, which it only uses for the preset sweep speed) zooms ArduPilot's
# camera (SIYI). The stm32 daemon reports it 0-1000 in its input reports (TCP
# INPUT_PORT 5021, msg 2003). Its position is the zoom: MAV_CMD_SET_CAMERA_ZOOM with
# ZOOM_TYPE_RANGE, 0 % = widest, 100 % = full zoom (ZOOM_REVERSE=1 turns it round).
# Not with a GoPro in the gimbal, nor while the HDMI menu is open.
MAV_CMD_SET_CAMERA_ZOOM = 531
ZOOM_TYPE_RANGE = 2
ZOOM_STEP_PCT = 2         # send when the wheel moved this much
ZOOM_TX_S = 0.2           # at most 5 zoom commands a second
INPUT_REPORT_LEN = 24     # u32 id 2003, u32 len, u64 time, u16 gimbal y, u16 rate, u16 batt, u16 spare

# Adaptive video FEC: the controller sees how many video packets its wfb_rx had
# to rebuild (FEC) or lost, and asks the Solo for more or less redundancy with
# COMMAND_LONG MAV_CMD_USER_2 (param1 k, param2 n) to compid 191; the Solo's
# mav_serial.py applies it to wfb_tx and goes back to its air.conf values by
# itself when the uplink is quiet. See FecAdapter.
MAV_CMD_VIDEO_FEC = 31011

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
#     and "close" / "switch" (= the A + B switch) to MENU_CTL_PORT. The stick
#     link itself is never paused.
#   - a copy of the downlink MAVLink goes to MENU_MAV_PORT (Solo settings reports).
MENU_STICK_HZ = 20
MENU_LEFT_CLOSE = 250      # us from centre on throttle or yaw closes the menu
MENU_ALIVE_S = 4.0
FLIGHT_BUTTONS = (BUTTON_IDS["fly"], BUTTON_IDS["rtl"], BUTTON_IDS["pause"])
PAUSE_BUTTON = BUTTON_IDS["pause"]   # in the menu: Save to vehicle (doesn't close it)

UINT16_MAX = 65535   # RC_CHANNELS_OVERRIDE: "ignore this channel"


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

    def gopro_set_request(self, tsys, tcomp, cmd_id, v0):
        # target_system, target_component, cmd_id, value[4]
        payload = struct.pack("<BBB4B", tsys, tcomp, cmd_id, v0, 0, 0, 0)
        return self.frame(218, 17, payload)


def build_v1_table():
    """msgid -> (crc_extra, v1 payload length), from the stock pymavlink."""
    table = {}
    try:
        from pymavlink.dialects.v10 import ardupilotmega as dialect
        for msgid, cls in dialect.mavlink_map.items():
            if msgid < 256:
                table[msgid] = (cls.crc_extra, struct.calcsize(cls.format))
    except Exception, e:
        log("pymavlink table unavailable (%s); only v1 frames reach the screen" % e)
    return table


class MavStream(object):
    """Re-frames a MAVLink byte stream (v1 and v2) split across datagrams."""

    def __init__(self, v1_table):
        self.buf = ""
        self.v1_table = v1_table
        self.v1 = 0
        self.v2_converted = 0
        self.v2_dropped = 0
        self.junk = 0

    def feed(self, data):
        """Returns a list of complete v1 frames (as strings)."""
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
                self.v1 += 1
                i += flen
            elif c == "\xfd":
                if n - i < 12:
                    break
                plen = ord(buf[i + 1])
                incompat = ord(buf[i + 2])
                flen = plen + 12 + (13 if incompat & 1 else 0)
                if n - i < flen:
                    break
                f = self.v2_to_v1(buf[i:i + flen], plen)
                if f:
                    out.append(f)
                    self.v2_converted += 1
                else:
                    self.v2_dropped += 1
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
    buttons that have a MODE_BUTTONS action. A long hold of A or B waits
    COMBO_WAIT_S first, so holding A + B (switch to stock) doesn't change modes."""
    COMBO_WAIT_S = 1.5

    def __init__(self, actions, combo_buttons):
        self.actions = actions
        self.combo = set(combo_buttons)
        self.state = {}
        self.pending = {}       # button id -> time its long-hold action is due

    def event(self, bid, ev, now):
        fired = []
        s = self.state.setdefault(bid, {"short": False, "long": False})
        if ev == EV_PRESS:
            s["short"] = s["long"] = False
            self.pending.pop(bid, None)
        elif ev == EV_CLICK_RELEASE:
            fired.append((bid, "press"))
        elif ev == EV_SHORT_HOLD:
            s["short"] = True
        elif ev == EV_LONG_HOLD:
            s["long"] = True
            if (bid, "long") in self.actions:
                if bid in self.combo:
                    self.pending[bid] = now + self.COMBO_WAIT_S
                else:
                    fired.append((bid, "long"))
        elif ev == EV_RELEASE:
            if s["short"] and not s["long"]:
                fired.append((bid, "short"))
            s["short"] = False
        return [f for f in fired if f in self.actions]

    def cancel(self, bids):
        for b in bids:
            self.pending.pop(b, None)

    def due(self, now):
        fired = [b for b, t in self.pending.items() if now >= t]
        for b in fired:
            del self.pending[b]
        return [(b, "long") for b in fired]


# ---------------------------------------------------------------- adaptive FEC

def read_wfb_pkt(path, last_ts):
    """Newest complete PKT line of a wfb_rx -l 1000 log, if newer than last_ts:
    (ts, all, dec_ok, fec_rec, lost) or None."""
    try:
        f = open(path)
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 2000))
        lines = f.read().split("\n")[:-1]     # the last piece may be half-written
        f.close()
    except (IOError, OSError):
        return None
    for line in reversed(lines):
        c = line.split("\t")
        if len(c) >= 3 and c[1] == "PKT":
            if c[0] == last_ts:
                return None
            v = c[2].split(":")
            try:
                return (c[0], int(v[0]), int(v[3]), int(v[4]), int(v[5]))
            except (ValueError, IndexError):
                return None
    return None


class FecAdapter(object):
    """Picks the video FEC level from the last seconds of wfb_rx counts.
    Per second: rate = rebuilt / received data packets; redundancy of k/n is (n-k)/k.
      up one level   rate > UP x this level's redundancy
      up to >= start any lost packet
      down one level DOWN_S s in a row with rate < DOWN x the LOWER level's
                     redundancy, nothing lost and video flowing; never within
                     HOLD_S of a step up
      start level    no video for 3 s (the Solo also goes back by itself)
    DOWN < UP, so a level it steps down to doesn't step straight back up.
    With 8/9 8/10 8/12 8/14: 8/12 -> 8/10 below 5% rebuilt, 8/10 -> 8/12 above 10%,
    8/10 -> 8/9 below 2.5%, 8/9 -> 8/10 above 5%, 8/12 -> 8/14 above 20%.
    """
    UP = 0.4
    DOWN = 0.2
    DOWN_S = 10
    HOLD_S = 20.0
    SETTLE_S = 2.5          # after a step down, the next 2 s of counts are skipped

    def __init__(self, levels, start):
        self.levels = levels
        self.start = levels.index(start)
        self.i = self.start
        self.good = 0
        self.hold_until = 0.0
        self.settle_until = 0.0
        self.quiet = 0

    def red(self, i):
        k, n = self.levels[i]
        return float(n - k) / k

    def update(self, now, all_, dec_ok, fec, lost):
        """One second of counts. Returns a reason string when the level changed."""
        old = self.i
        why = None
        if dec_ok + lost < 20:
            self.quiet += 1
            self.good = 0
            if self.quiet >= 3 and self.i != self.start:
                self.i = self.start
                why = "no video"
            return why
        self.quiet = 0
        if now < self.settle_until:
            # wfb_tx starts a new FEC session on every change; a few packets around
            # the switch can show as lost. Don't let that bounce the level back up.
            return None
        rate = float(fec) / max(1, dec_ok)
        if lost > 0:
            self.i = min(len(self.levels) - 1, max(self.i + 1, self.start))
            why = "%d lost" % lost
        elif rate > self.red(self.i) * self.UP:
            self.i = min(len(self.levels) - 1, self.i + 1)
            why = "%.1f%% rebuilt" % (rate * 100)
        if self.i != old:
            self.good = 0
            self.hold_until = now + self.HOLD_S
            return why
        if self.i > 0 and rate < self.red(self.i - 1) * self.DOWN:
            self.good += 1
        else:
            self.good = 0
        if self.good >= self.DOWN_S and now >= self.hold_until:
            self.i -= 1
            self.good = 0
            self.settle_until = now + self.SETTLE_S
            return "%.1f%% rebuilt for %d s" % (rate * 100, self.DOWN_S)
        return None

    def kn(self):
        return self.levels[self.i]


def parse_fec_levels(text):
    out = []
    for item in text.split():
        k, n = item.split("/")
        k, n = int(k), int(n)
        if not (1 <= k <= 32 and k <= n <= 2 * k):
            raise ValueError("FEC_LEVELS: bad %r" % item)
        out.append((k, n))
    return out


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


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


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
    triggers = ButtonTriggers(mode_actions, SWITCH_BUTTONS)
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

    rc_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rc_sock.bind(("127.0.0.1", int(cfg["RC_IN_PORT"])))
    down_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    down_sock.bind(("127.0.0.1", int(cfg["MAV_DOWNLINK_PORT"])))
    out_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # Separate socket for the screen, so anything stm32 sends back
    # (STM32-originated MAVLink) can be told apart and passed up the link.
    scr_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    scr_sock.bind(("127.0.0.1", 0))

    buttons = ButtonClient(int(cfg["BUTTON_PORT"]))
    stream = MavStream(build_v1_table())
    stm_stream = MavStream(build_v1_table())   # MAVLink the STM32 sends up
    log("rc_bridge up: rc<-udp:%s uplink->%s downlink<-udp:%s screen->%s rate=%s Hz map=%s"
        % (cfg["RC_IN_PORT"], uplink, cfg["MAV_DOWNLINK_PORT"], screen, rate,
           cfg["RC_MAP"]))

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
        elif os.path.exists("/var/run/solo-openipc-ng"):
            idle_text = "WFB-NG ch%s" % cfg.get("CHANNEL", "")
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
    # STM32 Fly / Pause button commands (see SOLO_BTN_CMDS)
    solo_btn = []           # (command, param1) to act on
    pause_mapped = any(k[0] == PAUSE_BUTTON for k in mode_actions)
    veh_landed = True       # HEARTBEAT system_status is STANDBY
    takeoff_req = None      # [altitude m, give up at, next send] while taking off
    arm_req_t = 0.0         # when the bridge last asked the autopilot to arm
    brake_follow = False    # Pause asked for Brake: Loiter after BRAKE_TO_LOITER_S
    brake_loiter_at = None
    combo_go = False
    switch_go = False       # A + B held: go back to stock
    switch_until = 0.0      # asking the Solo until this time (0 = not asking)
    next_switch_tx = 0.0
    switch_ack = None       # COMMAND_ACK result from the Solo
    fallback_s = float(cfg.get("SWITCH_FALLBACK_S", "45") or 0)
    bridge_t0 = time.time()
    fallback_done = False
    msg_text = ""           # temporary top-bar message
    armed_msg_t = 0.0       # show msg_text until this time
    next_idle = 0.0
    next_shot = 0.0
    # camera (see CAMERA_BUTTON)
    extras = None
    if int(cfg["OSD_EXTRAS_PORT"] or 0):
        extras = ("127.0.0.1", int(cfg["OSD_EXTRAS_PORT"]))
    gopro = None            # (status, capture_mode, flags, time) from GOPRO_HEARTBEAT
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
    # adaptive video FEC (see FecAdapter)
    fec_ad = None
    if cfg["FEC_ADAPT"] == "1":
        try:
            levels = parse_fec_levels(cfg["FEC_LEVELS"])
            start = parse_fec_levels(cfg["FEC_START"])[0]
            fec_ad = FecAdapter(levels, start)
            log("adaptive FEC: levels %s, start %d/%d" % (cfg["FEC_LEVELS"], start[0], start[1]))
        except (ValueError, IndexError), e:
            log("%s; adaptive FEC off" % e)
    wfb_log = os.path.join(cfg["LOG_DIR"], "wfb_rx-video.log")
    fec_ts = None           # timestamp of the last PKT line used
    next_fec_poll = 0.0
    next_fec_tx = 0.0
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
                d = rc_sock.recv(256)
                if len(d) == 26:
                    raw = struct.unpack("<8H", d[10:26])
                    raw_t = time.time()
                    st["rc_in"] += 1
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
                else:
                    st["rc_bad"] += 1
            elif s is down_sock:
                d = down_sock.recv(4096)
                st["down_dgrams"] += 1
                for dst in gcs_fwd:
                    out_sock.sendto(d, dst)
                # Always parse: the armed state guards settings mode even with
                # the screen telemetry off.
                frames = stream.feed(d)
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
                            tlog_fp = open(tpath, "wb")
                            tlog_flush = tnow
                            log("tlog started: %s" % tpath)
                        except IOError, e:
                            log("tlog open failed: %s" % e)
                            tlog_fp = None
                    if tlog_fp is not None:
                        hdr_ts = struct.pack(">Q", int(tnow * 1000000))
                        for fr_t in frames:
                            tlog_fp.write(hdr_ts + fr_t)
                        tlog_last = tnow
                        if tnow - tlog_flush >= 1.0:
                            tlog_fp.flush()
                            tlog_flush = tnow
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
                            triggers = ButtonTriggers(mode_actions, SWITCH_BUTTONS)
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
                    # COMMAND_ACK for our switch request: command u16, result u8
                    elif ord(f[5]) == 77 and len(f) >= 11 and switch_until and \
                            struct.unpack("<H", f[6:8])[0] == MAV_CMD_SOLO_NG:
                        switch_ack = ord(f[8])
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
                    elif ord(f[5]) == 77 and len(f) >= 11 and \
                            struct.unpack("<H", f[6:8])[0] == MAV_CMD_VIDEO_FEC:
                        if ord(f[8]) != 0 and st.get("fec_ack") != ord(f[8]):
                            log("Solo refused the video FEC change (COMMAND_ACK %d)" % ord(f[8]))
                        st["fec_ack"] = ord(f[8])
                    elif ord(f[5]) == MSG_GOPRO_HEARTBEAT and len(f) >= 11:
                        gopro = (ord(f[6]), ord(f[7]), ord(f[8]), time.time())
                    elif ord(f[5]) == MSG_GOPRO_SET_RESPONSE and len(f) >= 10 and \
                            ord(f[6]) == GOPRO_CMD_SHUTTER and ord(f[7]) != 0:
                        log("camera: the GoPro refused the shutter command")
                        msg_text = "GoPro refused"
                        armed_msg_t = time.time() + 3.0
                        next_shot = time.time()
                if screen_on and frames:
                    link_seq = send_link_packets(scr_sock, screen, frames, link_seq)
                    st["screen_tx"] += len(frames)
            elif s is scr_sock:
                d = scr_sock.recv(4096)
                # MAVLink from the STM32 itself (e.g. arm request on a Fly hold);
                # pass it up only when a real vehicle is present, never while
                # the idle screen is faking one.
                if veh_seen_t is not None and time.time() - veh_seen_t < 3.0:
                    keep = []
                    for fr in stm_stream.feed(d):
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
                            keep.append(fr)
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
                elif d.startswith("close") and menu_open:
                    menu_close = "menu"
                elif d.startswith("switch") and menu_open:
                    menu_close = "switch to Solo"
                    switch_go = True        # same checks as holding A + B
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
                                    and bid not in SWITCH_BUTTONS:
                                continue    # camera: no recording toggle while in the menu
                    if bid == CAMERA_BUTTON and not (menu_open and bid == menu_btn):
                        log("button %d event %d" % (bid, ev))
                        if ev == EV_CLICK_RELEASE:
                            cam_toggle = True
                    if bid in SETTINGS_BUTTONS or bid in SWITCH_BUTTONS:
                        log("button %d event %d" % (bid, ev))
                        if ev == EV_HELD:
                            held_t[bid] = active_t
                            for combo in (SETTINGS_BUTTONS, SWITCH_BUTTONS):
                                ts = [held_t.get(b) for b in combo]
                                if None not in ts and max(ts) - min(ts) <= SETTINGS_PAIR_S:
                                    if combo == SETTINGS_BUTTONS:
                                        combo_go = True
                                    else:
                                        switch_go = True
                                    held_t.clear()   # one action per hold
                    fired = triggers.event(bid, ev, active_t)
                    if combo_go or switch_go:
                        triggers.cancel(SWITCH_BUTTONS + SETTINGS_BUTTONS)
                    if menu_open and (bid in SWITCH_BUTTONS or bid == PAUSE_BUTTON):
                        fired = []          # A / B / Pause work the menu, not flight modes
                        triggers.cancel(SWITCH_BUTTONS + (PAUSE_BUTTON,))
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
        if not (combo_go or switch_go):
            mode_action.extend(triggers.due(now))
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
        # Camera button & auto-arm DVR: start / stop recording (DVR in camera mode, else GoPro / ArduPilot)
        gp_on = gopro is not None and now - gopro[3] < GOPRO_FRESH_S and gopro[0] == GOPRO_CONNECTED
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
        if cam_toggle:
            cam_toggle = False
            if os.path.exists(CAMERA_FLAG):
                dvr_auto_started = False
                dvr_want = "stop" if (dvr_proc is not None and dvr_proc.poll() is None) else "start"
            elif veh_seen_t is None or now - veh_seen_t > 3.0:
                log("camera button: no vehicle")
                msg_text = "No vehicle"
            elif gp_on:
                if gopro[1] == 0:           # video mode: toggle on the GoPro's own flag
                    want = 0 if gopro[2] & 1 else 1
                    msg_text = "Recording" if want else "Recording stopped"
                else:                       # photo / burst / time lapse: one shutter press
                    want = 1
                    msg_text = "Photo"
                log("camera button: GoPro shutter %d (mode %d)" % (want, gopro[1]))
                fr = writer.gopro_set_request(tsys, GIMBAL_COMPID, GOPRO_CMD_SHUTTER, want)
                out_sock.sendto(fr, uplink)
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
            if not veh_here or gp_on or menu_open:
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
        # Adaptive video FEC: one decision per wfb_rx stats line (1/s), sent to the Solo
        # on a change and repeated every 2 s (the Solo ignores repeats).
        if fec_ad and os.path.exists(MODE_FLAG) and not os.path.exists(SETTINGS_FLAG) \
                and not os.path.exists(CAMERA_FLAG):
            if now >= next_fec_poll:
                next_fec_poll = now + 0.5
                p = read_wfb_pkt(wfb_log, fec_ts)
                if p:
                    fec_ts = p[0]
                    why = fec_ad.update(now, p[1], p[2], p[3], p[4])
                    if why:
                        k, n = fec_ad.kn()
                        log("video FEC -> %d/%d (%s)" % (k, n, why))
                        st["fec"] = "%d/%d" % (k, n)
                        next_fec_tx = now
            if now >= next_fec_tx and veh_seen_t is not None and now - veh_seen_t < 3.0:
                next_fec_tx = now + 2.0
                k, n = fec_ad.kn()
                out_sock.sendto(writer.command_long(tsys, SOLO_COMPID, MAV_CMD_VIDEO_FEC,
                                                    float(k), float(n)), uplink)
        if extras and now >= next_extras:
            next_extras = now + 1.0
            if fec_ad and os.path.exists(MODE_FLAG) and not os.path.exists(CAMERA_FLAG):
                out_sock.sendto("fecr=%d/%d" % fec_ad.kn(), extras)
            if gp_on:
                out_sock.sendto("rec=%d;res=%s" % (gopro[2] & 1, "PHOTO" if gopro[1] == 1 else "GoPro"),
                                extras)
            elif cam_known:
                out_sock.sendto("rec=%d;res=" % cam_rec, extras)
        if combo_go and veh_armed:
            # Never pause the stick link while armed. veh_armed is the last
            # known state, so a link loss in flight still counts as armed.
            combo_go = False
            log("Preset 1 + Preset 2 held while armed: settings mode refused")
            msg_text = "ARMED: no settings"
            armed_msg_t = now + 5.0
            next_shot = now
        if switch_go:
            switch_go = False
            if veh_armed:
                log("A + B held while armed: switch to stock refused")
                msg_text = "ARMED: no switch"
            elif not os.path.exists(MODE_FLAG):
                log("A + B held, but not in Solo-NG mode (solo-ng-mode.sh)")
                msg_text = "Not in Solo-NG mode"
            elif os.path.exists(CAMERA_FLAG):
                log("A + B held in camera mode: no Solo to switch (settings page: Vehicle)")
                msg_text = "Camera mode"
            elif switch_until:
                log("A + B held: already asking the Solo")
                msg_text = "Switching to Solo"
            else:
                log("A + B held: asking the Solo to go back to stock")
                switch_until = now + SWITCH_WAIT_S
                next_switch_tx = now
                switch_ack = None
                msg_text = "Switching to Solo"
            armed_msg_t = now + 5.0
            next_shot = now
        if switch_until:
            go = False
            if switch_ack is not None:
                if switch_ack == 0:
                    log("Solo accepted: switching to stock")
                    go = True
                else:
                    log("Solo refused (COMMAND_ACK result %d)" % switch_ack)
                    msg_text = "Solo refused switch"
                switch_until = 0.0
            elif now >= switch_until:
                switch_until = 0.0
                if not veh_armed and (veh_seen_t is None or now - veh_seen_t > 3.0):
                    # Link already dead: the Solo goes back to stock by itself
                    # (no uplink for its fallback time), so follow it.
                    log("no answer and no link: switching to stock anyway")
                    go = True
                else:
                    log("no answer from the Solo: staying in Solo-NG mode")
                    msg_text = "Solo not answering"
            elif now >= next_switch_tx:
                next_switch_tx = now + 0.3
                out_sock.sendto(writer.command_long(tsys, SOLO_COMPID, MAV_CMD_SOLO_NG, 1.0),
                                uplink)
            if switch_until == 0.0:
                armed_msg_t = now + 5.0
                next_shot = now
                if go:
                    msg_text = "Switching to Solo"
                    children.append(spawn(MODE_STOCK_CMD))
        # Fallback: Solo-NG link silent for fallback_s with the vehicle disarmed
        # (a failed switch, or the Solo's own fallback / heat guard): back to stock.
        if fallback_s > 0 and not fallback_done and not veh_armed and not switch_until \
                and os.path.exists(MODE_FLAG) and not os.path.exists(SETTINGS_FLAG) \
                and not os.path.exists(CAMERA_FLAG):
            quiet_since = max(veh_seen_t or 0.0, bridge_t0, mtime(MODE_FLAG))
            if now - quiet_since > fallback_s:
                fallback_done = True
                log("no vehicle for %.0f s, disarmed: back to stock" % (now - quiet_since))
                children.append(spawn(MODE_STOCK_CMD + ["--fallback"]))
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
        if now >= next_tx:
            next_tx += period
            if next_tx < now:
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
                # disarmed quad, ArduPilot, STABILIZE, STANDBY; battery unknown;
                # EKF flags good so it doesn't sit on "Searching for GPS"
                f = [idle_mav.frame(0, 50, struct.pack("<IBBBBB", 0, 2, 3, 1, 3, 3)),
                     idle_mav.frame(1, 124, struct.pack("<IIIHHhHHHHHHb",
                                    0, 0, 0, 0, 0, -1, 0, 0, 0, 0, 0, 0, -1)),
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
