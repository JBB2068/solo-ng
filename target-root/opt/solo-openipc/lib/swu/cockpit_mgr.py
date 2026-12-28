#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
🛸 3DR Solo Cockpit Manager
Telemetry & Video Streaming Engine for 3DR Solo Web Utility.
Provides:
  - Live MAVLink v1/v2 telemetry parsing from ArduPilot over local UDP.
  - Video stream proxy receiving H.264 RTP from Sololink and broadcasting to browser.
  - Zero external dependencies - compatible with Python 2.7 & 3.x.
"""

import os
import sys
import math
import re
import time
import socket
import select
import base64
import struct
import threading

try:
    import queue
except ImportError:
    import Queue as queue

# Environment detection
IS_ON_SOLO = os.path.exists("/etc/sololink.conf") or os.path.exists("/firmware")
SOLO_COPTER_IP = "127.0.0.1" if IS_ON_SOLO else "10.1.1.10"
SOLO_COPTER_PORT = 14560
# telem_forwarder's local client ("inject") port on the Solo -- the same endpoint Open Solo's
# own shot manager uses (udpout:127.0.0.1:14560). Every local client gets its own copy of
# every MAVLink packet, so nothing is taken from Solex or anyone else. NEVER send to the
# Controller's 10.1.1.1:14550 from here: its telem_ctrl takes any sender with the Solo's IP
# as "the Solo's new address" and routes Solex's uplink (parameter requests) to us instead
# of the Pixhawk -- that is what left Solex stuck at "Reading Vehicle Parameters".
# Port 14550 on the Solo carries traffic *down* to the Controller/GCS, so not that either.
SOLO_TELEM_INJECT = ('127.0.0.1', 14560)
MAVLINK_IDLE_SECS = 10.0        # no browser for this long: close the MAVLink socket entirely
STREAM_MISSING_SECS = 3.0       # only ask for telemetry streams when ATTITUDE is really missing
SOLO_CONTROLLER_IP = "10.1.1.1"
SOLO_VIDEO_TCP_PORT = 5502
SOLO_VIDEO_UDP_PORT = 5600
# The Controller's app_server gives video to ONE app at a time and only takes the next one when
# the current app disconnects. Solex (or the 3DR app) also connects to the Solo's shot manager on
# TCP 5507, so a connection there from another device means an app wants video: the utility
# then gives up the video slot and only takes it back once that app has gone.
SOLO_SHOTMGR_PORT = 5507
APP_GONE_SECS = 3.0             # app must be gone this long before the utility takes video back


def find_app_on_shotmanager(port=SOLO_SHOTMGR_PORT, proc_file="/proc/net/tcp"):
    """IP of a device with an ESTABLISHED TCP connection to the Solo's shot manager, or None.
    Local (127.x) connections, the Solo's own address and the Controller's (its HDMI menu, settings
    page and Cockpit ask the shot manager too, and take no video) are ignored."""
    try:
        f = open(proc_file)
        try:
            lines = f.readlines()[1:]
        finally:
            f.close()
    except Exception:
        return None
    for line in lines:
        parts = line.split()
        if len(parts) < 4 or parts[3] != "01":          # 01 = ESTABLISHED
            continue
        try:
            lport = int(parts[1].split(":")[1], 16)
            rhex = parts[2].split(":")[0]
        except Exception:
            continue
        if lport != port or len(rhex) != 8:
            continue
        ip = ".".join(str(int(rhex[i:i + 2], 16)) for i in (6, 4, 2, 0))   # little-endian
        if ip.startswith("127.") or ip in ("0.0.0.0", "10.1.1.10", "10.1.1.1"):
            continue
        return ip
    return None

# ArduCopter Flight Modes
ARDUCOPTER_MODES = {
    0: "STABILIZE",
    1: "ACRO",
    2: "ALT_HOLD",
    3: "AUTO",
    4: "GUIDED",
    5: "LOITER",
    6: "RTL",
    7: "CIRCLE",
    9: "LAND",
    11: "DRIFT",
    13: "SPORT",
    14: "FLIP",
    15: "AUTOTUNE",
    16: "POSHOLD",
    17: "BRAKE",
    18: "THROW",
    19: "AVOID_ADSB",
    20: "GUIDED_NOGPS",
    21: "SMART_RTL",
    22: "FLOWHOLD",
    23: "FOLLOW",
    24: "ZIGZAG",
}

MODE_NAME_TO_ID = {v: k for k, v in ARDUCOPTER_MODES.items()}

GPS_FIX_TYPES = {
    0: "No GPS",
    1: "No Fix",
    2: "2D Fix",
    3: "3D Fix",
    4: "DGPS 3D",
    5: "RTK Float",
    6: "RTK Fixed"
}


HEARTBEAT_CRC_EXTRA = 50
AUTOPILOT_VERSION_MSGID = 148
AUTOPILOT_VERSION_CRC_EXTRA = 178
STATUSTEXT_MSGID = 253
STATUSTEXT_CRC_EXTRA = 83
LANDING_TARGET_MSGID = 149
LANDING_TARGET_CRC_EXTRA = 200
PARAM_REQUEST_READ_MSGID = 20
PARAM_REQUEST_READ_CRC_EXTRA = 214
PARAM_VALUE_MSGID = 22
PARAM_VALUE_CRC_EXTRA = 220
COMMAND_ACK_MSGID = 77
COMMAND_ACK_CRC_EXTRA = 143
MAV_FRAME_LOCAL_FRD = 20          # level, heading-aligned (ArduPilot 4.7 AC_PrecLand_MAVLink)
MAV_CMD_DO_MOUNT_CONTROL = 205
MAV_CMD_DO_AUX_FUNCTION = 218
MAV_MOUNT_MODE_MAVLINK_TARGETING = 2
MAV_MOUNT_MODE_RC_TARGETING = 3
AUX_FUNC_PRECISION_LOITER = 39
# Messages whose content we act on are only accepted with a valid CRC
# (STATUSTEXT too: a random 0xFE/0xFD byte must never put garbage text on the OSD bar)
# GoPro in the stock Solo gimbal (ardupilotmega dialect): the gimbal (component 154) speaks HeroBus
# to the GoPro and answers these; ArduPilot routes them between the gimbal port and the Solo link.
GOPRO_HEARTBEAT_MSGID = 215
GOPRO_HEARTBEAT_CRC_EXTRA = 101
GOPRO_GET_REQUEST_MSGID = 216
GOPRO_GET_REQUEST_CRC_EXTRA = 50
GOPRO_GET_RESPONSE_MSGID = 217
GOPRO_GET_RESPONSE_CRC_EXTRA = 202
GOPRO_SET_REQUEST_MSGID = 218
GOPRO_SET_REQUEST_CRC_EXTRA = 17
GOPRO_SET_RESPONSE_MSGID = 219
GOPRO_SET_RESPONSE_CRC_EXTRA = 162
SOLO_GIMBAL_COMPID = 154          # MAV_COMP_ID_GIMBAL
CHECKED_CRC_EXTRA = {0: HEARTBEAT_CRC_EXTRA, AUTOPILOT_VERSION_MSGID: AUTOPILOT_VERSION_CRC_EXTRA,
                     STATUSTEXT_MSGID: STATUSTEXT_CRC_EXTRA, PARAM_VALUE_MSGID: PARAM_VALUE_CRC_EXTRA,
                     COMMAND_ACK_MSGID: COMMAND_ACK_CRC_EXTRA, GOPRO_HEARTBEAT_MSGID: GOPRO_HEARTBEAT_CRC_EXTRA,
                     GOPRO_GET_RESPONSE_MSGID: GOPRO_GET_RESPONSE_CRC_EXTRA,
                     GOPRO_SET_RESPONSE_MSGID: GOPRO_SET_RESPONSE_CRC_EXTRA,
                     35: 244, 65: 118}    # RC_CHANNELS_RAW / RC_CHANNELS: the HDMI menu's stick
# MAVLink 2 leaves out the zero bytes at the end of a payload, so a valid message can be shorter than
# its fields (no satellites, a heading under 2.56 degrees, no RSSI). msgid: (full MAVLink 1 length,
# CRC extra): these are filled up again before decoding, once their CRC proves they are real.
MAVLINK2_PAD = {0: (9, HEARTBEAT_CRC_EXTRA), 1: (31, 124), 24: (30, 24), 30: (28, 39), 33: (28, 104),
                35: (22, 244), 65: (42, 118), 74: (20, 20), 147: (36, 154)}

# OSD messages bar: only real vehicle STATUSTEXT messages (never the utility's own notes)
OSD_HISTORY_MAX = 20      # kept on the server
OSD_HISTORY_SENT = 15     # sent to the browser with each telemetry poll
MAV_SEVERITY_NAMES = {0: "EMERGENCY", 1: "ALERT", 2: "CRITICAL", 3: "ERROR",
                      4: "WARNING", 5: "NOTICE", 6: "INFO", 7: "DEBUG"}


def clean_statustext(raw):
    """STATUSTEXT text field (bytes/str, up to 50 chars, NUL padded) -> clean text."""
    if not isinstance(raw, str):
        raw = raw.decode('ascii', 'ignore')       # Python 3 bytes
    else:
        try:
            raw = raw.decode('ascii', 'ignore')   # Python 2 str -> unicode
        except AttributeError:
            pass                                  # Python 3 str
    text = raw.split('\x00', 1)[0]               # text ends at the first NUL
    return ' '.join(text.split())                 # trim and collapse whitespace
_ARDUCOPTER_BANNER = re.compile(r"ArduCopter V(\d+\.\d+(?:\.\d+)?)")
# the test Cube firmware's resolution lines, the same for every camera: "Mount1: recording 1920x1080"
# (when first known) and "Mount1: recording 1080p" (after a change). "Siyi: ..." is the first test build.
_CAMERA_RESOLUTION = re.compile(r"^(?:Mount1|Siyi): recording (?:\d+x(\d+)|(\d+)p)$")


def camera_resolution_from_text(text):
    """STATUSTEXT -> the camera's recording height (720, 1080, 1440, 2160) or None."""
    m = _CAMERA_RESOLUTION.match(text or "")
    if not m:
        return None
    try:
        height = int(m.group(1) or m.group(2))
    except (TypeError, ValueError):
        return None
    return height if height > 0 else None


def _frame_crc_ok(data, start, end, crc_extra):
    """data[start:end] = frame without the magic byte and without the CRC;
    the two CRC bytes follow at data[end:end+2]."""
    if end + 2 > len(data):
        return False
    body = bytearray(data[start:end])
    body.append(crc_extra)
    got = bytearray(data[end:end + 2])
    return calc_x25_crc(body) == (got[0] | (got[1] << 8))


def _heartbeat_crc_ok(data, start, end):
    """HEARTBEAT frame check (CRC_EXTRA 50)."""
    return _frame_crc_ok(data, start, end, HEARTBEAT_CRC_EXTRA)


def calc_x25_crc(buf):
    """Compute X.25 / CRC16-MCRF4XX checksum for MAVLink packets."""
    crc = 0xffff
    for b in bytearray(buf):
        tmp = b ^ (crc & 0xff)
        tmp = (tmp ^ (tmp << 4)) & 0xff
        crc = ((crc >> 8) ^ (tmp << 8) ^ (tmp << 3) ^ (tmp >> 4)) & 0xffff
    return crc


class TelemetryState(object):
    """Thread-safe store for all live flight and vehicle telemetry."""
    def __init__(self):
        self.lock = threading.Lock()
        self.source = "mavlink"
        self.last_packet_time = 0.0
        self.packet_count = 0
        self.packet_rate = 0.0
        self.mavlink_connected = False
        self.mavlink_idle = True          # socket closed because no browser is using telemetry
        self.last_msg_time = {}           # msgid -> last time seen
        self.last_vehicle_heartbeat = 0.0
        self.copter_ip = SOLO_COPTER_IP
        self.copter_port = SOLO_COPTER_PORT
        
        # Vehicle status
        self.armed = False
        # ArduCopter version reported live by the Cube (AUTOPILOT_VERSION / boot banner)
        self.cube_version = None
        self.cube_version_time = 0.0      # when the Cube last confirmed it
        self.flight_mode = "LOITER"
        self.custom_mode = 5
        self.system_status = 3
        self.vibe_clip = 0
        self.last_status_text = "Listening for Solo MAVLink..."
        self.status_severity = 6
        self.mavlink_messages = [
            {"time": time.strftime("%H:%M:%S"), "text": "Listening for Solo MAVLink...", "severity": 6}
        ]
        self.msg_seq = 0              # bumps on every new log message (lets clients skip the log)
        # OSD messages bar (vehicle STATUSTEXT only). session changes when the utility
        # restarts, so the browser knows ids started over.
        self.osd_session = "%d" % int(time.time() * 1000)
        self.osd_seq = 0
        self.osd_messages = []
        
        # Attitude (Degrees)
        self.pitch = 0.0
        self.roll = 0.0
        self.yaw = 0.0
        self.pitch_rate = 0.0
        self.roll_rate = 0.0
        self.yaw_rate = 0.0
        
        # VFR HUD
        self.airspeed = 0.0
        self.groundspeed = 0.0
        self.heading = 0.0
        self.throttle = 0
        self.alt_msl = 0.0
        self.alt_rel = 0.0
        self.climb_rate = 0.0
        
        # Battery (Solo 4S LiPo)
        self.voltage = 0.0
        self.current = 0.0
        self.battery_remaining = 0
        self.consumed_mah = 0
        self.cell_count = 4
        self.cell_voltage = 0.0
        self.battery_temp = 25.0
        self.est_flight_time_min = 0.0
        
        # GPS
        self.gps_fix_type = 0
        self.gps_fix_label = "No GPS"
        self.satellites = 0
        self.hdop = 99.99
        self.vdop = 99.99
        self.gps_time = 0.0               # time.time() of the last GPS_RAW_INT (compass card freshness)
        self.lat = 0.0
        self.lon = 0.0
        self.position_time = 0.0          # time.time() of the last GLOBAL_POSITION_INT
        self.vel_ned = (0.0, 0.0, 0.0)    # m/s north, east, down from GLOBAL_POSITION_INT

        # Navigation / Home
        self.home_lat = 0.0
        self.home_lon = 0.0
        self.home_alt = 0.0
        self.home_set = False
        self.distance_to_home = 0.0
        self.bearing_to_home = 0.0
        
        # Link quality
        self.rssi = 100
        self.rc_sticks = None             # (roll, pitch, time) from RC_CHANNELS(_RAW): osd_menu
        self.remrssi = 100
        self.rxerrors = 0
        self.fixed = 0

    def add_message(self, text, severity=6):
        """Append a status message and preserve up to 100 entries."""
        entry = {
            "time": time.strftime("%H:%M:%S"),
            "text": text,
            "severity": severity
        }
        self.last_status_text = text
        self.status_severity = severity
        self.mavlink_messages.append(entry)
        self.msg_seq += 1
        if len(self.mavlink_messages) > 100:
            self.mavlink_messages = self.mavlink_messages[-100:]

    def add_osd_message(self, text, severity, now=None):
        """Record one vehicle STATUSTEXT for the OSD bar. Caller holds self.lock."""
        try:
            severity = int(severity)
        except (TypeError, ValueError):
            severity = 6
        severity = min(max(severity, 0), 7)
        if now is None:
            now = time.time()
        self.osd_seq += 1
        entry = {
            "id": self.osd_seq,
            "text": text,
            "severity": severity,
            "severity_name": MAV_SEVERITY_NAMES[severity],
            "timestamp": round(now, 3),
            "time": time.strftime("%H:%M:%S", time.localtime(now)),
        }
        self.osd_messages.append(entry)
        if len(self.osd_messages) > OSD_HISTORY_MAX:
            self.osd_messages = self.osd_messages[-OSD_HISTORY_MAX:]
        return entry

    def osd_payload(self):
        """OSD bar data for the telemetry JSON. Caller holds self.lock."""
        recent = [dict(m) for m in self.osd_messages[-OSD_HISTORY_SENT:]]
        return {
            "session": self.osd_session,
            "seq": self.osd_seq,
            "latest": recent[-1] if recent else None,
            "messages": recent,
        }

    def update_distance_bearing(self):
        """Compute range and bearing to home waypoint if fix available."""
        if not self.home_set and self.gps_fix_type >= 3 and (self.lat != 0.0 or self.lon != 0.0):
            self.home_lat = self.lat
            self.home_lon = self.lon
            self.home_alt = self.alt_msl
            self.home_set = True
            self.add_message("Home position locked: %.6f, %.6f" % (self.home_lat, self.home_lon), 6)

        if self.home_set and (self.lat != 0.0 or self.lon != 0.0):
            dlat = math.radians(self.lat - self.home_lat)
            dlon = math.radians(self.lon - self.home_lon)
            lat1 = math.radians(self.home_lat)
            lat2 = math.radians(self.lat)
            a = math.sin(dlat/2.0)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon/2.0)**2
            c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
            self.distance_to_home = round(6371000.0 * c, 1)

            y = math.sin(dlon) * math.cos(lat2)
            x = math.cos(lat1)*math.sin(lat2) - math.sin(lat1)*math.cos(lat2)*math.cos(dlon)
            brg = math.degrees(math.atan2(y, x))
            self.bearing_to_home = round((brg + 360.0) % 360.0, 1)

    def to_dict(self):
        with self.lock:
            now = time.time()
            is_alive = self.mavlink_connected and (now - self.last_packet_time < 3.0)

            vid_status = {}
            try:
                if 'video_manager' in globals() and video_manager:
                    vid_status = video_manager.get_status()
            except Exception:
                pass

            hdg = self.heading
            if hdg < 0 or hdg > 360:
                hdg = self.yaw
            norm_hdg = round((hdg % 360.0 + 360.0) % 360.0, 1)
            norm_yaw = round((self.yaw % 360.0 + 360.0) % 360.0, 1)

            return {
                # High-level link status
                "source": self.source,
                "mavlink_idle": self.mavlink_idle,
                "connected": is_alive,
                "mavlink_online": is_alive,
                "mavlink_connected": is_alive,
                "server_time": now,

                # Flat keys for backward compatibility
                "armed": self.armed,
                "flight_mode": self.flight_mode or "UNKNOWN",
                "custom_mode": self.custom_mode,
                "system_status": self.system_status,
                "pitch": round(self.pitch, 2),
                "roll": round(self.roll, 2),
                "yaw": norm_yaw,
                "airspeed": round(self.airspeed, 1),
                "groundspeed": round(self.groundspeed, 1),
                "heading": norm_hdg,
                "throttle": int(self.throttle),
                "alt_msl": round(self.alt_msl, 1),
                "alt_rel": round(self.alt_rel, 1),
                "climb_rate": round(self.climb_rate, 2),
                "voltage": round(self.voltage, 2),
                "cell_voltage": round(self.cell_voltage, 2),
                "current": round(self.current, 1),
                "battery_remaining": int(self.battery_remaining),
                "consumed_mah": int(self.consumed_mah),
                "battery_temp": round(self.battery_temp, 1),
                "est_flight_time_min": round(self.est_flight_time_min, 1),
                "gps_fix_type": int(self.gps_fix_type),
                "gps_fix_label": self.gps_fix_label,
                "satellites": int(self.satellites),
                "hdop": round(self.hdop, 2),
                "vdop": round(self.vdop, 2),
                "lat": self.lat,
                "lon": self.lon,
                "distance_to_home": round(self.distance_to_home, 1),
                "bearing_to_home": round(self.bearing_to_home, 1),
                "packet_rate": round(self.packet_rate, 1),
                "rssi": int(self.rssi),
                "last_status_text": self.last_status_text,
                "status_severity": self.status_severity,
                "mavlink_messages": self.mavlink_messages[-50:],

                # Nested schema expected by cockpit.js
                "attitude": {
                    "pitch": round(self.pitch, 2),
                    "roll": round(self.roll, 2),
                    "yaw": norm_yaw,
                    "pitch_rate": round(self.pitch_rate, 2),
                    "roll_rate": round(self.roll_rate, 2),
                    "yaw_rate": round(self.yaw_rate, 2)
                },
                "hud": {
                    "airspeed": round(self.airspeed, 1),
                    "groundspeed": round(self.groundspeed, 1),
                    "heading": norm_hdg,
                    "throttle": int(self.throttle),
                    "alt_msl": round(self.alt_msl, 1),
                    "alt_rel": round(self.alt_rel, 1),
                    "climb_rate": round(self.climb_rate, 2)
                },
                "battery": {
                    "voltage": round(self.voltage, 2),
                    "cell_voltage": round(self.cell_voltage, 2),
                    "current": round(self.current, 1),
                    "remaining_pct": int(self.battery_remaining),
                    "consumed_mah": int(self.consumed_mah),
                    "temperature_c": round(self.battery_temp, 1),
                    "flight_time_min": round(self.est_flight_time_min, 1)
                },
                "gps": {
                    "fix_type": int(self.gps_fix_type),
                    "fix_label": self.gps_fix_label,
                    "satellites": int(self.satellites),
                    "hdop": round(self.hdop, 2),
                    "vdop": round(self.vdop, 2),
                    "lat": self.lat,
                    "lon": self.lon,
                    "alt_msl": round(self.alt_msl, 1),
                    "distance_to_home": round(self.distance_to_home, 1),
                    "bearing_to_home": round(self.bearing_to_home, 1)
                },
                "nav": {
                    "distance_to_home": round(self.distance_to_home, 1),
                    "bearing_to_home": round(self.bearing_to_home, 1)
                },
                "status": {
                    "armed": self.armed,
                    "flight_mode": self.flight_mode or "UNKNOWN",
                    "custom_mode": self.custom_mode,
                    "copter_endpoint": "127.0.0.1:14560",
                    "packet_rate_hz": round(self.packet_rate, 1),
                    "rssi_pct": int(self.rssi),
                    "vibe_clip": int(self.vibe_clip),
                    "messages": self.mavlink_messages[-50:]
                },
                "messages": self.mavlink_messages[-50:],
                "messages_seq": self.msg_seq,
                "osd": self.osd_payload(),
                "video": vid_status
            }


class LiveMAVLinkClient(threading.Thread):
    """Low-latency direct UDP MAVLink client."""
    def __init__(self, state, host=SOLO_COPTER_IP, port=SOLO_COPTER_PORT):
        super(LiveMAVLinkClient, self).__init__()
        self.daemon = True
        self.state = state
        self.host = host
        self.port = port
        self.running = False
        self.sock = None
        self.seq = 0
        self.last_heartbeat_sent = 0.0
        self.last_stream_req_sent = 0.0
        self.last_version_req_sent = 0.0
        self.param_values = {}            # PARAM_VALUE seen on the link: name -> (value, time), under state.lock
        self.command_acks = {}            # COMMAND_ACK seen on the link: command -> (result, time), under state.lock
        self.gopro_heartbeat = None       # GOPRO_HEARTBEAT: (status, capture_mode, flags, time), under state.lock
        self.gopro_get = {}               # GOPRO_GET_RESPONSE: cmd -> (status, (4 value bytes), time), under state.lock
        self.gopro_set = {}               # GOPRO_SET_RESPONSE: cmd -> (status, time), under state.lock
        self.last_rate_time = time.time()
        self.pkt_counter = 0

    def get_socket(self):
        if self.sock is not None:
            return self.sock
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(('0.0.0.0', 0))
            s.setblocking(False)
            self.sock = s
            return self.sock
        except Exception:
            return None

    def send_packet(self, packet_bytes):
        s = self.get_socket()
        if not s:
            return
        for dest in (SOLO_TELEM_INJECT,):
            try:
                s.sendto(packet_bytes, dest)
            except Exception:
                pass

    def build_mavlink_v1_packet(self, msgid, payload, crc_extra):
        self.seq = (self.seq + 1) & 0xff
        sysid = 254
        compid = 1
        plen = len(payload)
        header = struct.pack('<BBBBBB', 0xfe, plen, self.seq, sysid, compid, msgid)
        crc_data = header[1:] + payload + (bytes([crc_extra]) if sys.version_info[0] >= 3 else chr(crc_extra))
        crc = calc_x25_crc(crc_data)
        return header + payload + struct.pack('<H', crc)

    def send_gcs_heartbeat(self):
        """Send GCS heartbeat (msg ID 0, CRC extra 50)."""
        payload = struct.pack('<IBBBBB', 0, 6, 8, 0, 0, 3)
        pkt = self.build_mavlink_v1_packet(0, payload, 50)
        self.send_packet(pkt)

    def request_data_streams(self):
        """Request ArduPilot to stream telemetry at 10 Hz (msg ID 66, CRC extra 148)."""
        payload = struct.pack('<HBBBB', 10, 1, 1, 0, 1)
        pkt = self.build_mavlink_v1_packet(66, payload, 148)
        self.send_packet(pkt)

    def send_arm_command(self, arm=True):
        """Send MAV_CMD_COMPONENT_ARM_DISARM (400) via COMMAND_LONG."""
        param1 = 1.0 if arm else 0.0
        payload = struct.pack('<fffffffHBBB', param1, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 400, 1, 1, 0)
        pkt = self.build_mavlink_v1_packet(76, payload, 152)
        self.send_packet(pkt)

    def request_autopilot_version(self):
        """MAV_CMD_REQUEST_AUTOPILOT_CAPABILITIES (520) -> the Cube answers with AUTOPILOT_VERSION."""
        payload = struct.pack('<fffffffHBBB', 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 520, 1, 1, 0)
        pkt = self.build_mavlink_v1_packet(76, payload, 152)
        self.send_packet(pkt)

    def send_set_mode_command(self, custom_mode):
        """Send SET_MODE (msg ID 11, CRC extra 89)."""
        payload = struct.pack('<IBB', int(custom_mode), 1, 1)
        pkt = self.build_mavlink_v1_packet(11, payload, 89)
        self.send_packet(pkt)

    def send_command_long(self, command, params):
        """COMMAND_LONG (msg ID 76, CRC extra 152) to the Cube. params: up to 7 floats."""
        p = [float(x) for x in params] + [0.0] * (7 - len(params))
        payload = struct.pack('<fffffffHBBB', p[0], p[1], p[2], p[3], p[4], p[5], p[6], int(command), 1, 1, 0)
        self.send_packet(self.build_mavlink_v1_packet(76, payload, 152))

    def send_gopro_get(self, cmd):
        """GOPRO_GET_REQUEST to the Solo gimbal; the answer comes back as GOPRO_GET_RESPONSE."""
        payload = struct.pack('<BBB', 1, SOLO_GIMBAL_COMPID, int(cmd))
        self.send_packet(self.build_mavlink_v1_packet(GOPRO_GET_REQUEST_MSGID, payload, GOPRO_GET_REQUEST_CRC_EXTRA))

    def send_gopro_set(self, cmd, value):
        """GOPRO_SET_REQUEST to the Solo gimbal. value: up to 4 bytes."""
        v = [int(x) & 0xff for x in value][:4] + [0] * (4 - len(value[:4]))
        payload = struct.pack('<BBB4B', 1, SOLO_GIMBAL_COMPID, int(cmd), v[0], v[1], v[2], v[3])
        self.send_packet(self.build_mavlink_v1_packet(GOPRO_SET_REQUEST_MSGID, payload, GOPRO_SET_REQUEST_CRC_EXTRA))

    def wait_gopro_answer(self, kind, cmd, since, timeout=1.5):
        """The gimbal's GOPRO_GET_RESPONSE (kind 'get' -> (status, value)) or GOPRO_SET_RESPONSE
        (kind 'set' -> (status, None)) for cmd, if one came after since within timeout. -> or None."""
        deadline = time.time() + timeout
        table = self.gopro_get if kind == "get" else self.gopro_set
        while True:
            with self.state.lock:
                got = table.get(int(cmd))
            if got is not None and got[-1] >= since:
                return (got[0], got[1] if kind == "get" else None)
            if time.time() >= deadline:
                return None
            time.sleep(0.05)

    def wait_command_ack(self, command, since, timeout=1.0):
        """The Cube's COMMAND_ACK result for command, if one came after since (time.time()) within
        timeout seconds. -> MAV_RESULT (0 accepted, 3 unsupported, 4 failed, ...) or None."""
        deadline = time.time() + timeout
        while True:
            with self.state.lock:
                got = self.command_acks.get(int(command))
            if got is not None and got[1] >= since:
                return got[0]
            if time.time() >= deadline:
                return None
            time.sleep(0.05)

    def read_params(self, names, timeout=3.0, max_age=0.0, resend=0.7):
        """Read a few parameters over this (already running) telemetry link: PARAM_REQUEST_READ
        to the Cube, answers picked up by decode_payload. No new connection, so it works in flight
        while the Cockpit is open. max_age: a value seen on the link that recently (any PARAM_VALUE:
        a parameter list download, a change on the Parameters tab) counts without asking again.
        resend: seconds between requests for what is still missing. -> {NAME: value or None}"""
        names = [n.upper() for n in names]
        note_demand()
        start = time.time()
        deadline = start + timeout
        oldest = start - max_age
        next_send = 0.0
        while True:
            now = time.time()
            with self.state.lock:
                got = dict((n, self.param_values[n][0]) for n in names
                           if n in self.param_values and self.param_values[n][1] >= oldest)
            if len(got) == len(names) or now >= deadline:
                break
            if now >= next_send and self.state.mavlink_connected:
                for n in names:
                    if n not in got:
                        pid = n.encode("ascii")[:16]
                        payload = struct.pack('<hBB16s', -1, 1, 1, pid + b'\x00' * (16 - len(pid)))
                        self.send_packet(self.build_mavlink_v1_packet(
                            PARAM_REQUEST_READ_MSGID, payload, PARAM_REQUEST_READ_CRC_EXTRA))
                next_send = now + resend
            time.sleep(0.05)
        return dict((n, got.get(n)) for n in names)

    def send_landing_target(self, angle_x, angle_y, distance, size_x, size_y):
        """LANDING_TARGET (msg ID 149, CRC extra 200), MAVLink 1 fields only, in MAV_FRAME_LOCAL_FRD:
        the Solo's gimbal keeps the camera level, so ArduPilot only has to turn it by the heading."""
        payload = struct.pack('<QfffffBB', int(time.time() * 1e6) & 0xffffffffffffffff,
                              angle_x, angle_y, distance, size_x, size_y, 0, MAV_FRAME_LOCAL_FRD)
        self.send_packet(self.build_mavlink_v1_packet(LANDING_TARGET_MSGID, payload, LANDING_TARGET_CRC_EXTRA))

    def _close_socket(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    def run(self):
        self.running = True
        while self.running:
            if not mavlink_wanted():
                # Nobody is using the web utility: no socket, no heartbeats, no requests.
                # telem_forwarder drops us as a client and Solex has the link to itself.
                if self.sock is not None or not self.state.mavlink_idle:
                    self._close_socket()
                    with self.state.lock:
                        self.state.mavlink_connected = False
                        self.state.mavlink_idle = True
                    self.last_heartbeat_sent = 0.0
                    self.last_stream_req_sent = 0.0
                    self.last_version_req_sent = 0.0
                time.sleep(0.2)
                continue
            if self.state.mavlink_idle:
                with self.state.lock:
                    self.state.mavlink_idle = False
            if getattr(self, 'paused', False) and not _flash_running():
                # flash_mgr pauses this link before flashing the Cube and never un-pauses it. A Full
                # Install reboots the Solo anyway, but after a Cube Only install the link (and with it
                # the Cockpit and the header's ArduCopter version) stayed dead until the next restart.
                self.paused = False
                print("[telemetry] Cube flashing finished: MAVLink link resumed")
            if getattr(self, 'paused', False):
                # Telemetry hold released (e.g. during native calibration)
                if self.sock is not None:
                    try:
                        self.sock.close()
                    except Exception:
                        pass
                    self.sock = None
                time.sleep(0.1)
                continue
            s = self.get_socket()
            if not s:
                time.sleep(1.0)
                continue

            now = time.time()

            # Heartbeat every 1 second
            if now - self.last_heartbeat_sent >= 1.0:
                self.send_gcs_heartbeat()
                self.last_heartbeat_sent = now

            # Ask for telemetry streams only if ATTITUDE isn't arriving already (normally the
            # Controller/Solex have set the rates; overriding them would disturb Solex).
            if now - self.last_stream_req_sent >= 5.0 and \
                    now - self.state.last_msg_time.get(30, 0.0) > STREAM_MISSING_SECS and \
                    now - self.state.last_vehicle_heartbeat < STREAM_MISSING_SECS:
                self.request_data_streams()
                self.last_stream_req_sent = now

            # Ask the Cube which ArduCopter it runs: every 5 s until known, then every 60 s
            if now - self.last_version_req_sent >= (60.0 if self.state.cube_version else 5.0):
                self.request_autopilot_version()
                self.last_version_req_sent = now

            # Packet rate calculation
            if now - self.last_rate_time >= 1.0:
                dt = now - self.last_rate_time
                with self.state.lock:
                    self.state.packet_rate = round(self.pkt_counter / dt, 1)
                self.pkt_counter = 0
                self.last_rate_time = now

            try:
                rlist, _, _ = select.select([s], [], [], 0.05)
            except Exception:
                time.sleep(0.05)
                continue

            if not rlist:
                if now - self.state.last_packet_time > 3.0:
                    with self.state.lock:
                        self.state.mavlink_connected = False
                        # the Cube may be rebooting into different firmware: ask again
                        self.state.cube_version = None
                continue

            try:
                data, addr = s.recvfrom(2048)
                if data:
                    self.pkt_counter += 1
                    self.parse_mavlink_bytes(data)
            except Exception:
                pass

    def parse_mavlink_bytes(self, data):
        idx = 0
        datalen = len(data)

        while idx < datalen:
            magic = ord(data[idx:idx+1]) if sys.version_info[0] < 3 else data[idx]

            # MAVLink v1 (0xFE)
            if magic == 0xFE:
                if idx + 6 > datalen:
                    break
                plen = ord(data[idx+1:idx+2]) if sys.version_info[0] < 3 else data[idx+1]
                sysid = ord(data[idx+3:idx+4]) if sys.version_info[0] < 3 else data[idx+3]
                compid = ord(data[idx+4:idx+5]) if sys.version_info[0] < 3 else data[idx+4]
                msgid = ord(data[idx+5:idx+6]) if sys.version_info[0] < 3 else data[idx+5]
                total_len = 6 + plen + 2
                if idx + total_len > datalen:
                    break
                # The stream is scanned for 0xFE, so random bytes can look like a
                # frame. Never let an unchecked "HEARTBEAT" change the armed state.
                if msgid in CHECKED_CRC_EXTRA and not _frame_crc_ok(data, idx + 1, idx + 6 + plen, CHECKED_CRC_EXTRA[msgid]):
                    idx += 1
                    continue
                payload = data[idx+6:idx+6+plen]
                self.decode_payload(msgid, payload, sysid, compid)
                idx += total_len

            # MAVLink v2 (0xFD)
            elif magic == 0xFD:
                if idx + 10 > datalen:
                    break
                plen = ord(data[idx+1:idx+2]) if sys.version_info[0] < 3 else data[idx+1]
                incompat_flags = ord(data[idx+2:idx+3]) if sys.version_info[0] < 3 else data[idx+2]
                sysid = ord(data[idx+5:idx+6]) if sys.version_info[0] < 3 else data[idx+5]
                compid = ord(data[idx+6:idx+7]) if sys.version_info[0] < 3 else data[idx+6]
                b7 = ord(data[idx+7:idx+8]) if sys.version_info[0] < 3 else data[idx+7]
                b8 = ord(data[idx+8:idx+9]) if sys.version_info[0] < 3 else data[idx+8]
                b9 = ord(data[idx+9:idx+10]) if sys.version_info[0] < 3 else data[idx+9]
                msgid = b7 | (b8 << 8) | (b9 << 16)
                sig_len = 13 if (incompat_flags & 0x01) else 0
                total_len = 10 + plen + 2 + sig_len
                if idx + total_len > datalen:
                    break
                if msgid in CHECKED_CRC_EXTRA and not _frame_crc_ok(data, idx + 1, idx + 10 + plen, CHECKED_CRC_EXTRA[msgid]):
                    idx += 1
                    continue
                payload = data[idx+10:idx+10+plen]
                full_len, crc_extra = MAVLINK2_PAD.get(msgid, (0, 0))
                if plen < full_len and _frame_crc_ok(data, idx + 1, idx + 10 + plen, crc_extra):
                    payload = payload + b'\x00' * (full_len - plen)
                self.decode_payload(msgid, payload, sysid, compid)
                idx += total_len
            else:
                idx += 1

    def decode_payload(self, msgid, payload, sysid=1, compid=1):
        if sysid == 254:
            return

        now = time.time()
        with self.state.lock:
            if not self.state.mavlink_connected:
                self.state.add_message("Connected to Solo MAVLink on %s:%d" % (self.state.copter_ip, self.state.copter_port), 6)
            
            self.state.last_packet_time = now
            self.state.mavlink_connected = True
            self.state.last_msg_time[msgid] = now

            try:
                # HEARTBEAT (0)
                if msgid == 0 and len(payload) >= 9:
                    custom_mode, mtype, autopilot, base_mode, sys_status = struct.unpack('<IBBBB', payload[:8])
                    if (autopilot == 3 or mtype in (1, 2, 3, 4, 12, 13, 14, 15)) and sysid not in (254, 255) \
                            and compid == 1 and mtype not in (6, 26, 27):
                        new_mode = ARDUCOPTER_MODES.get(custom_mode, "MODE %d" % custom_mode)
                        if self.state.flight_mode != new_mode:
                            self.state.add_message("Mode: %s" % new_mode, 6)
                            self.state.flight_mode = new_mode
                            self.state.custom_mode = custom_mode
                        
                        self.state.last_vehicle_heartbeat = now
                        is_armed = bool(base_mode & 128)
                        if self.state.armed != is_armed:
                            try:
                                sys.stdout.write("[%s] [telemetry] %s from sysid=%d compid=%d type=%d autopilot=%d base_mode=0x%02x\n" % (
                                    time.strftime("%H:%M:%S"), "ARMED" if is_armed else "DISARMED",
                                    sysid, compid, mtype, autopilot, base_mode))
                                sys.stdout.flush()
                            except Exception:
                                pass
                            self.state.add_message("MOTORS ARMED" if is_armed else "MOTORS DISARMED", 4 if is_armed else 6)
                            self.state.armed = is_armed
                            # home Wi-Fi is dropped by wifi_mgr.start_arm_interlock()
                        
                        self.state.system_status = sys_status

                # SYS_STATUS (1)
                elif msgid == 1 and len(payload) >= 18:
                    # SYS_STATUS on the wire: 3 x uint32, load, voltage_battery, current_battery,
                    # drop_rate_comm, errors_comm, errors_count1-4 (uint16 each), battery_remaining
                    # (int8) at byte 30. MAVLink 2 drops trailing zero bytes, so pad it back.
                    p31 = payload[:31] + b'\x00' * (31 - min(len(payload), 31))
                    v_mv, c_ca = struct.unpack('<Hh', p31[14:18])
                    rem_pct = struct.unpack('<b', p31[30:31])[0]
                    if v_mv > 0:
                        self.state.voltage = round(v_mv / 1000.0, 2)
                        self.state.cell_voltage = round(self.state.voltage / 4.0, 2)
                    if c_ca >= 0:
                        self.state.current = round(c_ca / 100.0, 1)
                    if rem_pct >= 0:
                        if self.state.battery_remaining > 20 and rem_pct <= 20:
                            self.state.add_message("WARNING: Low Battery (%d%%)" % rem_pct, 4)
                        self.state.battery_remaining = rem_pct
                        if self.state.current > 2.0:
                            rem_ah = (rem_pct / 100.0) * 5.2
                            self.state.est_flight_time_min = round((rem_ah / self.state.current) * 60.0, 1)

                # GPS_RAW_INT (24)
                elif msgid == 24 and len(payload) >= 30:
                    t_usec, lat_e7, lon_e7, alt_mm, eph, epv, vel, cog, fix_t, sats = struct.unpack('<QiiiHHHHBB', payload[:30])
                    if fix_t >= 2 and self.state.gps_fix_type < 2:
                        self.state.add_message("GPS 3D Fix acquired (%d sats)" % sats, 6)
                    self.state.gps_fix_type = fix_t
                    self.state.gps_fix_label = GPS_FIX_TYPES.get(fix_t, "Fix %d" % fix_t)
                    self.state.satellites = sats
                    self.state.hdop = round(eph / 100.0, 2)
                    self.state.vdop = round(epv / 100.0, 2)
                    self.state.gps_time = time.time()
                    if fix_t >= 2:
                        self.state.lat = lat_e7 / 1e7
                        self.state.lon = lon_e7 / 1e7
                        self.state.alt_msl = round(alt_mm / 1000.0, 1)
                        self.state.update_distance_bearing()

                # ATTITUDE (30)
                elif msgid == 30 and len(payload) >= 28:
                    time_boot, roll, pitch, yaw, rspeed, pspeed, yspeed = struct.unpack('<Iffffff', payload[:28])
                    self.state.roll = round(math.degrees(roll), 2)
                    self.state.pitch = round(math.degrees(pitch), 2)
                    self.state.yaw = round((math.degrees(yaw) + 360.0) % 360.0, 2)
                    self.state.roll_rate = round(math.degrees(rspeed), 2)
                    self.state.pitch_rate = round(math.degrees(pspeed), 2)
                    self.state.yaw_rate = round(math.degrees(yspeed), 2)

                # GLOBAL_POSITION_INT (33)
                elif msgid == 33 and len(payload) >= 28:
                    time_boot, lat_e7, lon_e7, alt_msl_mm, alt_rel_mm, vx, vy, vz, hdg_cdeg = struct.unpack('<IiiiihhhH', payload[:28])
                    self.state.lat = lat_e7 / 1e7
                    self.state.lon = lon_e7 / 1e7
                    self.state.alt_msl = round(alt_msl_mm / 1000.0, 1)
                    self.state.alt_rel = round(alt_rel_mm / 1000.0, 1)
                    self.state.heading = round(hdg_cdeg / 100.0, 1)
                    self.state.climb_rate = round(-vz / 100.0, 2)
                    self.state.vel_ned = (vx / 100.0, vy / 100.0, vz / 100.0)
                    self.state.position_time = time.time()
                    self.state.update_distance_bearing()

                # VFR_HUD (74)
                elif msgid == 74 and len(payload) >= 8:
                    # VFR_HUD on the wire: airspeed, groundspeed, alt, climb (floats), then heading
                    # (int16) and throttle (uint16). Its alt is above sea level, so the height above
                    # home (alt_rel) comes from GLOBAL_POSITION_INT only. MAVLink 2 drops trailing
                    # zero bytes, so pad it back.
                    p20 = payload[:20] + b'\x00' * (20 - min(len(payload), 20))
                    aspd, gspd, alt_msl, climb, hdg, thr = struct.unpack('<ffffhH', p20)
                    self.state.airspeed = round(aspd, 1)
                    self.state.groundspeed = round(gspd, 1)
                    self.state.heading = round(float(hdg), 1)
                    self.state.throttle = int(thr)
                    self.state.climb_rate = round(climb, 2)

                # PARAM_VALUE (22): kept for read_params()
                elif msgid == PARAM_VALUE_MSGID and len(payload) >= 8:
                    p25 = payload[:25] + b'\x00' * (25 - min(len(payload), 25))
                    value, _count, _index, pid, _ptype = struct.unpack('<fHH16sB', p25)
                    name = pid.split(b'\x00')[0].decode('ascii', 'replace').upper()
                    if name:
                        self.param_values[name] = (float(value), now)

                # COMMAND_ACK (77): kept for wait_command_ack()
                elif msgid == COMMAND_ACK_MSGID and len(payload) >= 2 and compid == 1:
                    # MAVLink 2 drops trailing zero bytes: result 0 (accepted) can arrive as 2 bytes
                    command, result = struct.unpack('<HB', (payload[:3] + b'\x00\x00\x00')[:3])
                    self.command_acks[command] = (result, now)

                # GoPro in the Solo gimbal (MAVLink 2 drops trailing zero bytes: pad them back)
                elif msgid == GOPRO_HEARTBEAT_MSGID:
                    status, mode, flags = struct.unpack('<BBB', (payload[:3] + b'\x00\x00\x00')[:3])
                    self.gopro_heartbeat = (status, mode, flags, now)
                elif msgid == GOPRO_GET_RESPONSE_MSGID and len(payload) >= 1:
                    cmd, status, v0, v1, v2, v3 = struct.unpack('<BB4B', (payload[:6] + b'\x00' * 6)[:6])
                    self.gopro_get[cmd] = (status, (v0, v1, v2, v3), now)
                elif msgid == GOPRO_SET_RESPONSE_MSGID and len(payload) >= 1:
                    cmd, status = struct.unpack('<BB', (payload[:2] + b'\x00\x00')[:2])
                    self.gopro_set[cmd] = (status, now)

                # BATTERY_STATUS (147)
                elif msgid == 147 and len(payload) >= 35:
                    consumed_mah, energy, temp = struct.unpack('<iih', payload[:10])
                    if consumed_mah > 0:
                        self.state.consumed_mah = consumed_mah
                    if temp > -100:
                        self.state.battery_temp = round(temp / 100.0, 1)

                # COMMAND_ACK (77)
                elif msgid == 77 and len(payload) >= 3:
                    cmd, result = struct.unpack('<HB', payload[:3])
                    if cmd == 520:
                        return   # our own background version request; not shown in the HUD log
                    res_map = {0: "ACCEPTED", 1: "TEMPORARILY_REJECTED", 2: "DENIED", 3: "UNSUPPORTED", 4: "FAILED", 5: "IN_PROGRESS", 6: "CANCELLED"}
                    cmd_map = {400: "ARM/DISARM", 176: "DO_SET_MODE", 20: "NAV_TAKEOFF", 21: "NAV_LAND", 22: "NAV_RTL",
                               MAV_CMD_DO_MOUNT_CONTROL: "CAMERA ANGLE", MAV_CMD_DO_AUX_FUNCTION: "AUX FUNCTION"}
                    cname = cmd_map.get(cmd, "CMD_%d" % cmd)
                    rname = res_map.get(result, "CODE_%d" % result)
                    self.state.add_message("ACK: %s -> %s" % (cname, rname), 4 if result != 0 else 6)

                # STATUSTEXT (253): goes to the message log AND the OSD bar
                elif msgid == STATUSTEXT_MSGID and len(payload) >= 2:
                    sev = ord(payload[0:1]) if sys.version_info[0] < 3 else payload[0]
                    raw_text = clean_statustext(payload[1:min(len(payload), 51)])
                    if raw_text:
                        self.state.add_message(raw_text, sev)
                        self.state.add_osd_message(raw_text, sev, now)
                        m = _ARDUCOPTER_BANNER.search(raw_text)
                        if m and compid == 1:
                            self.state.cube_version = m.group(1)
                            self.state.cube_version_time = now
                            _remember_cube_version(m.group(1))
                        height = camera_resolution_from_text(raw_text) if compid == 1 else None
                        if height:
                            self.state.camera_resolution = height

                # AUTOPILOT_VERSION (148): flight_sw_version = major<<24 | minor<<16 | patch<<8 | type
                elif msgid == AUTOPILOT_VERSION_MSGID and compid == 1:
                    payload = payload + b"\x00" * max(0, 20 - len(payload))   # MAVLink 2 trims trailing zeros
                    fsw = struct.unpack('<I', payload[16:20])[0]
                    major, minor, patch = (fsw >> 24) & 0xff, (fsw >> 16) & 0xff, (fsw >> 8) & 0xff
                    if major:
                        self.state.cube_version = "%d.%d.%d" % (major, minor, patch)
                        self.state.cube_version_time = now
                        _remember_cube_version(self.state.cube_version)

                # RC_CHANNELS_RAW (35)
                elif msgid == 35 and len(payload) >= 22:
                    rssi = ord(payload[21:22]) if sys.version_info[0] < 3 else payload[21]
                    self.state.rssi = int(rssi * 100.0 / 255.0)
                    if compid == 1:
                        roll, pitch = struct.unpack('<HH', payload[4:8])
                        self.state.rc_sticks = (roll, pitch, now)

                # RC_CHANNELS (65): the right stick for the HDMI menu (osd_menu)
                elif msgid == 65 and len(payload) >= 8 and compid == 1:
                    roll, pitch = struct.unpack('<HH', payload[4:8])
                    if 800 < roll < 2200 and 800 < pitch < 2200:
                        self.state.rc_sticks = (roll, pitch, now)

            except Exception:
                pass


def parse_rtp_h264(data, fu_buffer):
    """RFC 6184 H.264 RTP depacketizer for raw Annex-B NAL units (no loss handling;
    kept for compatibility -- the live pipeline uses RtpH264Depacketizer)."""
    if len(data) < 12:
        return [], fu_buffer
    payload = data[12:]
    if not payload:
        return [], fu_buffer
    
    nals = []
    nal_header = ord(payload[0:1]) if sys.version_info[0] < 3 else payload[0]
    nal_type = nal_header & 0x1F

    if 1 <= nal_type <= 23:
        nals.append(b'\x00\x00\x00\x01' + payload)
        fu_buffer = b''
    elif nal_type == 24:
        idx = 1
        while idx + 2 <= len(payload):
            nsize = struct.unpack('>H', payload[idx:idx+2])[0]
            idx += 2
            if idx + nsize <= len(payload):
                nals.append(b'\x00\x00\x00\x01' + payload[idx:idx+nsize])
            idx += nsize
        fu_buffer = b''
    elif nal_type == 28:
        if len(payload) < 2:
            return [], fu_buffer
        fu_header = ord(payload[1:2]) if sys.version_info[0] < 3 else payload[1]
        start_bit = bool(fu_header & 0x80)
        end_bit = bool(fu_header & 0x40)
        orig_type = fu_header & 0x1F
        reconstructed_nal_byte = struct.pack('B', (nal_header & 0xE0) | orig_type)
        
        if start_bit:
            fu_buffer = b'\x00\x00\x00\x01' + reconstructed_nal_byte + payload[2:]
        else:
            if fu_buffer:
                fu_buffer += payload[2:]
        
        if end_bit and fu_buffer:
            nals.append(fu_buffer)
            fu_buffer = b''
    
    return nals, fu_buffer


def _byte(buf, i):
    return ord(buf[i:i + 1]) if sys.version_info[0] < 3 else buf[i]


RTP_MAX_LOSS_GAP = 500               # a bigger forward jump is a stream restart, not loss
RTP_RESYNC_LATE_RUN = 8              # this many 'late' packets in a row = the stream restarted


class RtpH264Depacketizer(object):
    """RFC 6184 depacketizer that checks RTP sequence numbers.

    A fragmented NAL (FU-A) that lost any packet is dropped instead of being glued
    together from the pieces that did arrive: a truncated or merged slice is worse for
    the browser's decoder than a missing one. Later frames still go through (the
    decoder conceals the gap until the next keyframe), so the picture keeps moving."""

    def __init__(self):
        self.expected_seq = None
        self.ssrc = None
        self.fu_parts = None          # list of byte strings for the FU-A being rebuilt
        self.lost_packets = 0
        self.dropped_nals = 0
        self.late_packets = 0
        self.late_run = 0             # late packets in a row (a restarted stream looks like this)
        self.stream_restarts = 0

    def _restart(self):
        self.stream_restarts += 1
        self.late_run = 0
        if self.fu_parts is not None:
            self.fu_parts = None
            self.dropped_nals += 1

    def feed(self, data):
        """One RTP packet in -> list of complete Annex-B NAL units out."""
        if len(data) < 12:
            return []
        b0 = _byte(data, 0)
        if (b0 >> 6) != 2:                       # not RTP version 2
            return []
        seq = struct.unpack('>H', data[2:4])[0]
        hdr_len = 12 + 4 * (b0 & 0x0F)           # CSRC list
        if b0 & 0x10 and len(data) >= hdr_len + 4:   # header extension
            ext_words = struct.unpack('>H', data[hdr_len + 2:hdr_len + 4])[0]
            hdr_len += 4 + 4 * ext_words
        payload = data[hdr_len:]
        if b0 & 0x20 and payload:                # padding
            pad = _byte(payload, len(payload) - 1)
            payload = payload[:len(payload) - pad] if pad <= len(payload) else b''

        ssrc = struct.unpack('>I', data[8:12])[0]
        if ssrc != self.ssrc:
            # The Solo restarted its encoder (new SSRC and a random new sequence number):
            # follow the new stream instead of treating it as loss or as late packets.
            if self.ssrc is not None:
                self._restart()
            self.ssrc = ssrc
            self.expected_seq = None
        if self.expected_seq is not None and seq != self.expected_seq:
            gap = (seq - self.expected_seq) & 0xFFFF
            if gap < 0x8000 and gap <= RTP_MAX_LOSS_GAP:   # packets went missing
                self.lost_packets += gap
                self.late_run = 0
                if self.fu_parts is not None:
                    self.fu_parts = None
                    self.dropped_nals += 1
            elif gap < 0x8000:                    # far ahead: the stream jumped, resync
                self._restart()
            else:                                 # late / duplicate packet: ignore it ...
                self.late_packets += 1
                self.late_run += 1
                if self.late_run < RTP_RESYNC_LATE_RUN:
                    return []
                self._restart()                   # ... unless they keep coming: resync
        else:
            self.late_run = 0
        self.expected_seq = (seq + 1) & 0xFFFF

        if not payload:
            return []
        nal_header = _byte(payload, 0)
        nal_type = nal_header & 0x1F
        out = []
        if 1 <= nal_type <= 23:
            if self.fu_parts is not None:        # FU-A never finished
                self.fu_parts = None
                self.dropped_nals += 1
            out.append(b'\x00\x00\x00\x01' + payload)
        elif nal_type == 24:                     # STAP-A
            idx = 1
            while idx + 2 <= len(payload):
                nsize = struct.unpack('>H', payload[idx:idx + 2])[0]
                idx += 2
                if nsize and idx + nsize <= len(payload):
                    out.append(b'\x00\x00\x00\x01' + payload[idx:idx + nsize])
                idx += nsize
        elif nal_type == 28 and len(payload) >= 2:   # FU-A
            fu_header = _byte(payload, 1)
            if fu_header & 0x80:                 # start
                if self.fu_parts is not None:
                    self.dropped_nals += 1
                rebuilt = struct.pack('B', (nal_header & 0xE0) | (fu_header & 0x1F))
                self.fu_parts = [b'\x00\x00\x00\x01', rebuilt, payload[2:]]
            elif self.fu_parts is not None:
                self.fu_parts.append(payload[2:])
            # (a middle/end piece without its start is simply discarded)
            if fu_header & 0x40 and self.fu_parts is not None:
                out.append(b''.join(self.fu_parts))
                self.fu_parts = None
        return out


def _read_ue(bits, pos):
    """Exp-Golomb ue(v) from a '0'/'1' string. Returns (value, new_pos) or (None, pos)."""
    zeros = 0
    while pos < len(bits) and bits[pos] == '0':
        zeros += 1
        pos += 1
    if pos >= len(bits) or zeros > 16:
        return None, pos
    pos += 1
    if pos + zeros > len(bits):
        return None, pos
    rest = int(bits[pos:pos + zeros], 2) if zeros else 0
    return (1 << zeros) - 1 + rest, pos + zeros


def slice_is_intra(nal):
    """True for an I (or SI) slice. nal = Annex-B NAL with its 4-byte start code."""
    head = bytearray(nal[5:17])
    raw = bytearray()
    zeros = 0
    for b in head:                      # undo emulation prevention (00 00 03)
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        raw.append(b)
        zeros = zeros + 1 if b == 0 else 0
    bits = ''.join(format(b, '08b') for b in raw)
    first_mb, pos = _read_ue(bits, 0)
    if first_mb is None:
        return False
    slice_type, pos = _read_ue(bits, pos)
    return slice_type is not None and slice_type % 5 in (2, 4)


def relabel_as_idr(nal):
    """Mark a slice as IDR so the browser's muxer (JMuxer) treats it as a sync frame.
    This is what the utility always did for a viewer's first frame; it is now only
    used for I-slices and as the fallback when no keyframe arrives in time."""
    hdr = _byte(nal, 4)
    new = (hdr & 0xE0) | 5
    return nal[:4] + (chr(new) if sys.version_info[0] < 3 else bytes([new])) + nal[5:]


# Per-viewer buffering: a viewer that falls further behind than this is skipped
# forward to the next keyframe instead of building up delay.
VIEWER_MAX_BACKLOG_FRAMES = 8          # ~1/3 s at the Solo's 24 fps
GOP_CACHE_MAX_FRAMES = 72              # ~3 s; longer keyframe intervals just aren't cached
GOP_CACHE_FRESH_SECS = 0.5             # the cache is dropped after a gap in the video
KEYFRAME_WAIT_SECS = 1.0               # a viewer waits this long for an IDR/I-frame, then starts anyway
VIDEO_SOCKET_SNDBUF = 32768            # kernel send buffer per viewer (Linux doubles it)
VIDEO_SOCKET_TIMEOUT = 5.0             # a viewer that accepts nothing for this long is dropped
VIDEO_IP_TOS = 0x80                    # DSCP CS4 -> Wi-Fi WMM "video" access category


class VideoViewer(object):
    """One browser's video feed: a small frame-aware buffer filled by the receiver
    thread and drained by that browser's HTTP thread."""

    def __init__(self):
        self.cond = threading.Condition()
        self.chunks = []              # Annex-B NAL units waiting to be sent
        self.frames = 0               # slices (= frames on the Solo) in self.chunks
        self.waiting_idr = True       # start (and restart after a skip) on a keyframe
        self.waiting_since = time.time()
        self.skips = 0
        self.legacy_starts = 0
        self.closed = False

    def push(self, nal, nal_type, sps, pps, intra=False):
        """nal_type 1/5 = slice; intra = I-slice. Keyframe = IDR or I-slice."""
        with self.cond:
            if self.closed:
                return
            is_slice = nal_type in (1, 5)
            keyframe = nal_type == 5 or (nal_type == 1 and intra)
            if self.waiting_idr:
                if not is_slice:
                    return
                if not keyframe and time.time() - self.waiting_since < KEYFRAME_WAIT_SECS:
                    return            # wait briefly for a keyframe ...
                if not keyframe:
                    self.legacy_starts += 1   # ... the Solo sends few: start the old way
                self.waiting_idr = False
                self.chunks = []
                self.frames = 0
                if nal_type != 5:
                    nal = relabel_as_idr(nal)
                nal_type = 5
            elif is_slice and self.frames >= VIEWER_MAX_BACKLOG_FRAMES:
                # Too far behind (slow Wi-Fi, stalled tab): throw the backlog away and
                # resume at the next keyframe, so the delay never builds up.
                self.chunks = []
                self.frames = 0
                self.skips += 1
                if not keyframe:
                    self.waiting_idr = True
                    self.waiting_since = time.time()
                    return
                if nal_type != 5:
                    nal = relabel_as_idr(nal)
                nal_type = 5
            if nal_type == 5:
                # Every keyframe goes out with the current SPS/PPS, so a resolution
                # change (Solo varStreamRes) or a fresh decoder always has them.
                if sps:
                    self.chunks.append(sps)
                if pps:
                    self.chunks.append(pps)
            self.chunks.append(nal)
            if is_slice:
                self.frames += 1
            self.cond.notify()

    def preload(self, chunks):
        """Start a new viewer from the cached keyframe group (instant picture)."""
        with self.cond:
            self.chunks = list(chunks)
            self.frames = sum(1 for c in chunks if (_byte(c, 4) & 0x1F) in (1, 5))
            self.waiting_idr = False
            self.cond.notify()

    def take(self, timeout):
        """Everything queued, as one buffer (fewer, larger writes). None on timeout."""
        with self.cond:
            if not self.chunks and not self.closed:
                self.cond.wait(timeout)
            if not self.chunks:
                return None
            data = b''.join(self.chunks)
            self.chunks = []
            self.frames = 0
            return data

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify()


class SoloVideoManager(threading.Thread):
    """
    Manages the 3DR Solo HDMI live video pipeline.
    1. Keeps a TCP keepalive to 10.1.1.1:5502 to register client IP for video.
    2. Binds UDP port 5600 for incoming RTP H.264 video packets.
    3. Depacketizes RTP into Annex-B H.264 NAL units, dropping damaged fragments.
    4. Caches SPS/PPS and the current keyframe group, and fans the stream out to
       browser viewers, each with a small frame-aware buffer.
    """
    def __init__(self, controller_ip=SOLO_CONTROLLER_IP, tcp_port=SOLO_VIDEO_TCP_PORT, udp_port=SOLO_VIDEO_UDP_PORT):
        super(SoloVideoManager, self).__init__()
        self.daemon = True
        self.controller_ip = controller_ip
        self.tcp_port = tcp_port
        self.udp_port = udp_port
        self.running = False
        self.force_reconnect_flag = False
        
        self.lock = threading.Lock()
        self.subscribers = []
        self.sps = None
        self.pps = None
        self.gop = []                 # NAL units since the last keyframe (for instant start)
        self.last_frame_time = 0.0
        # keyframe diagnostics (shown in /api/video/status)
        self.nal_type_counts = {}
        self.keyframes_idr = 0
        self.keyframes_islice = 0
        self.last_key_time = 0.0
        self.frames_since_key = 0
        self.key_interval_frames = None
        self.total_skips = 0
        self.total_legacy_starts = 0
        self.depacketizer = RtpH264Depacketizer()
        
        # Diagnostics
        self.handshake_connected = False
        self.streaming_active = False
        self.app_holding_video = None     # IP of the app (Solex) the video slot was given to
        self._app_last_seen = 0.0
        self.packet_count = 0
        self.bytes_received = 0
        self.last_packet_time = 0.0
        self.kbps = 0.0
        self._rate_calc_time = time.time()
        self._rate_calc_bytes = 0

    def subscribe(self):
        """Register a new HTTP/browser viewer. Returns its VideoViewer."""
        viewer = VideoViewer()
        with self.lock:
            # Only a live keyframe group is useful; after a gap it would just be old video
            fresh = time.time() - self.last_frame_time < GOP_CACHE_FRESH_SECS
            if self.gop and self.sps and self.pps and fresh:
                viewer.preload([self.sps, self.pps] + self.gop)
            self.subscribers.append(viewer)
        return viewer

    def unsubscribe(self, viewer):
        """Unregister an HTTP/browser viewer."""
        with self.lock:
            if viewer in self.subscribers:
                self.subscribers.remove(viewer)
                self.total_skips += getattr(viewer, 'skips', 0)
                self.total_legacy_starts += getattr(viewer, 'legacy_starts', 0)
        try:
            viewer.close()
        except Exception:
            pass

    def request_reconnect(self):
        """RESTART VIDEO: re-register with the Controller and start viewers on a fresh keyframe."""
        self.force_reconnect_flag = True
        with self.lock:
            self.gop = []
            for v in self.subscribers:
                with v.cond:
                    v.chunks = []
                    v.frames = 0
                    v.waiting_idr = True
                    v.waiting_since = time.time()

    def broadcast_nal(self, nal_data):
        """Distribute a completed NAL unit to all viewers."""
        if len(nal_data) < 5:
            return
        nal_type = _byte(nal_data, 4) & 0x1F
        intra = nal_type == 1 and slice_is_intra(nal_data)
        with self.lock:
            self.nal_type_counts[nal_type] = self.nal_type_counts.get(nal_type, 0) + 1
            if nal_type == 7:
                self.sps = nal_data
                return
            if nal_type == 8:
                self.pps = nal_data
                return
            now = time.time()
            if now - self.last_frame_time > GOP_CACHE_FRESH_SECS:
                self.gop = []             # stream paused: cached frames are stale
            self.last_frame_time = now
            if nal_type in (1, 5):
                self.frames_since_key += 1
            if nal_type == 5 or intra:
                self.keyframes_idr += nal_type == 5
                self.keyframes_islice += intra
                if self.last_key_time:
                    self.key_interval_frames = self.frames_since_key
                self.last_key_time = now
                self.frames_since_key = 0
                self.gop = [nal_data if nal_type == 5 else relabel_as_idr(nal_data)]
            elif self.gop:
                if len(self.gop) >= GOP_CACHE_MAX_FRAMES:
                    self.gop = []
                else:
                    self.gop.append(nal_data)
            viewers = list(self.subscribers)
            sps, pps = self.sps, self.pps
        for v in viewers:
            try:
                v.push(nal_data, nal_type, sps, pps, intra)
            except Exception:
                pass

    def get_status(self):
        """Return video diagnostics dictionary."""
        now = time.time()
        is_active = (now - self.last_packet_time < 2.5) if self.last_packet_time > 0 else False
        return {
            "handshake_connected": self.handshake_connected,
            "yielded_to_app": self.app_holding_video,
            "streaming_active": is_active,
            "packet_count": self.packet_count,
            "kbps": round(self.kbps, 1),
            "subscribers": len(self.subscribers),
            "lost_packets": self.depacketizer.lost_packets,
            "dropped_nals": self.depacketizer.dropped_nals,
            "late_packets": self.depacketizer.late_packets,
            "stream_restarts": self.depacketizer.stream_restarts,
            "viewer_skips": self.total_skips + sum(getattr(v, 'skips', 0) for v in list(self.subscribers)),
            "viewer_fallback_starts": self.total_legacy_starts + sum(getattr(v, 'legacy_starts', 0) for v in list(self.subscribers)),
            "keyframes_idr": self.keyframes_idr,
            "keyframes_islice": self.keyframes_islice,
            "keyframe_interval_frames": self.key_interval_frames,
            "last_keyframe_sec_ago": round(now - self.last_key_time, 1) if self.last_key_time else None,
            "nal_types": dict((str(k), v) for k, v in self.nal_type_counts.items()),
            "last_packet_sec_ago": round(now - self.last_packet_time, 1) if self.last_packet_time > 0 else None
        }

    def _app_wants_video(self):
        """True while Solex (or another app) is connected to the shot manager, plus APP_GONE_SECS."""
        now = time.time()
        ip = find_app_on_shotmanager()
        if ip:
            if self.app_holding_video != ip:
                print("[video] %s connected to the shot manager: giving the video to it" % ip)
            self.app_holding_video = ip
            self._app_last_seen = now
            return True
        if self.app_holding_video and now - self._app_last_seen < APP_GONE_SECS:
            return True
        if self.app_holding_video:
            print("[video] %s has gone: the utility can take the video back" % self.app_holding_video)
        self.app_holding_video = None
        return False

    def _handshake_worker(self):
        """Background worker keeping the TCP handshake alive to 10.1.1.1:5502."""
        while self.running:
            sock = None
            if len(self.subscribers) == 0 or self._app_wants_video():
                self.handshake_connected = False
                import time
                time.sleep(1.0)
                continue

            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(4.0)
                sock.connect((self.controller_ip, self.tcp_port))
                self.handshake_connected = True
                last_ping = 0.0
                
                while self.running:
                    if len(self.subscribers) == 0:
                        break
                    if self._app_wants_video():
                        break             # Solex is here: free the slot so it gets the video

                    now = time.time()
                    if now - last_ping >= 2.0:
                        try:
                            # 4-byte length prefix (serves as heartbeat to app_server.py)
                            sock.sendall(struct.pack('!I', 4))
                            last_ping = now
                        except Exception:
                            break

                    r, _, _ = select.select([sock], [], [], 1.0)
                    if getattr(self, 'force_reconnect_flag', False):
                        self.force_reconnect_flag = False
                        break
                        
                    if r:
                        try:
                            data = sock.recv(1024)
                            if not data:
                                break
                        except Exception:
                            break
            except Exception:
                self.handshake_connected = False
                import time
                time.sleep(1.0)
            finally:
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass
                        
    def run(self):
        self.running = True
        
        hs_thread = threading.Thread(target=self._handshake_worker)
        hs_thread.daemon = True
        hs_thread.start()

        udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        try:
            udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1048576)
        except Exception:
            pass
        if hasattr(socket, 'SIO_UDP_CONNRESET'):
            try:
                udp_sock.ioctl(socket.SIO_UDP_CONNRESET, False)
            except Exception:
                pass
        
        try:
            udp_sock.bind(('0.0.0.0', self.udp_port))
            udp_sock.settimeout(1.0)
        except Exception as e:
            print("[!] Could not bind UDP %d for video: %s" % (self.udp_port, e))
            return

        while self.running:
            try:
                data, addr = udp_sock.recvfrom(65536)
            except socket.timeout:
                continue
            except (socket.error, OSError):
                time.sleep(0.01)
                continue
            except Exception:
                time.sleep(0.01)
                continue

            now = time.time()
            self.packet_count += 1
            self.bytes_received += len(data)
            self.last_packet_time = now
            self._rate_calc_bytes += len(data)

            if now - self._rate_calc_time >= 1.0:
                elapsed = now - self._rate_calc_time
                self.kbps = (self._rate_calc_bytes * 8.0) / (elapsed * 1024.0)
                self._rate_calc_bytes = 0
                self._rate_calc_time = now

            for nal in self.depacketizer.feed(data):
                self.broadcast_nal(nal)

        try:
            udp_sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Smart Shots
# Open Solo's shot manager (TCP 5507) runs the Smart Shots. It takes ONE app at a time and
# rejects a second one from another address, so the utility connects only while a shot it
# started is running and hangs up as soon as the shot ends -- Solex can connect again then.
# The shot manager tells the connected app whenever the shot ends (Fly button, mode change,
# disarm, error) by sending current shot -1. Orbit, Cable Cam, Pano and Zip Line are ended
# by the shot manager if their app disconnects, so the connection is held for the whole shot.
# Packets (shotmanager/app_packet.py): little-endian uint32 type, uint32 length, value.
# ---------------------------------------------------------------------------
SHOT_MSG_GET_CURRENT_SHOT = 0     # shot manager -> app: '<i' current shot
SHOT_MSG_SET_CURRENT_SHOT = 1     # app -> shot manager: '<i' shot to enter, -1 ends the shot
SHOT_MSG_SHOT_ERROR = 21          # shot manager -> app: '<I' why the shot did not start
SHOT_ERRORS = {
    0: "the Solo's position estimate (EKF) is not good enough yet",
    1: "the Solo is not armed",
    2: "the Solo is in a failsafe",
}
APP_SHOT_NONE = -1
SHOT_CONNECT_TIMEOUT = 3.0        # connect, then the shot manager's greeting (current shot)
SHOT_REPLY_TIMEOUT = 4.0          # answer to SET_CURRENT_SHOT

# (id, name, reason it cannot be started here or None). Ids from shotmanager/shots.py.
# Most startable ones are the shots the Controller's A/B buttons can start
# (shots.CAN_START_FROM_ARTOO): once started they are run with the Controller.
# Follow also needs the pilot's position (PilotLocation, from the SoloLink Viewer app).
# Selfie and Multipoint need packets an app normally sends; the utility sends them itself.
SMART_SHOTS = [
    (1, "Orbit", None),
    (2, "Cable Cam", None),
    (7, "Pano", None),
    (3, "Zip Line", None),
    (8, "Rewind", None),
    (9, "Transect", None),
    (10, "Return Home", None),
    (5, "Follow", None),
    (0, "Selfie", None),
    (6, "Multipoint Cable Cam", None),
]
SMART_SHOT_NAMES = dict((s[0], s[1]) for s in SMART_SHOTS)

# Selfie (shotmanager/selfie.py): the app sends three SOLO_MESSAGE_LOCATION packets on the app
# connection ('<ddf' lat, lon, alt above home): the start and end of the path, then the point
# the camera keeps looking at. selfie.py then switches to GUIDED and waits; SOLO_SHOT_OPTIONS
# ('<f' cruise speed) flies it to the end, back to the start (it turns round by itself) and stops.
# Pause on the Controller pauses it, the sticks move along the path, Fly ends it.
SELFIE_SHOT = 0
SHOT_MSG_SHOT_OPTIONS = 20
SELFIE_DEFAULTS = {"distance": 30.0, "rise": 15.0, "speed": 3.0}
SELFIE_LIMITS = {"distance": (5.0, 100.0), "rise": (0.0, 50.0), "speed": (1.0, 8.0)}   # m, m, m/s (MAX_SPEED 8)
SELFIE_MAX_ALT = 120.0            # m above home: the end of the path is never higher
SELFIE_MIN_ALT = 2.0              # m: the Solo must be flying
VEHICLE_POSITION_MAX_AGE = 3.0    # s: older telemetry is not used to plan a shot

# Multipoint Cable Cam (shotmanager/multipoint.py): A on the Controller records a point, B records
# the last one and builds the cable. The shot manager then sends SOLO_SPLINE_PLAY and every point
# (SOLO_SPLINE_POINT '<hfIddffffh': version, alt ref, index, lat, lon, alt, pitch, yaw, p, status)
# and waits for the app's SOLO_SPLINE_ATTACH ('<I' point index): the Solo flies onto the cable
# there at 2 m/s and reports SOLO_SPLINE_ATTACH back. The utility attaches at the last point,
# where B left the Solo. On the cable the right stick flies along it.
MULTIPOINT_SHOT = 6
SHOT_MSG_SPLINE_RECORD = 50
SHOT_MSG_SPLINE_PLAY = 51
SHOT_MSG_SPLINE_POINT = 52
SHOT_MSG_SPLINE_ATTACH = 57
MULTIPOINT_ATTACH_DELAY = 0.3     # s after PLAY: all points have arrived by then


def _offset_location(lat, lon, north, east):
    """lat, lon moved north / east metres (flat earth)."""
    return (lat + math.degrees(north / EARTH_RADIUS),
            lon + math.degrees(east / (EARTH_RADIUS * math.cos(math.radians(lat)))))


def selfie_path(vehicle, subject, distance, rise):
    """The Selfie path: vehicle {lat, lon, alt, heading} -> ((start), (end), (look at)), each
    (lat, lon, alt above home). It starts where the Solo is and goes `distance` m further away
    from the subject (lat, lon) and `rise` m up. subject None: straight ahead of the Solo, as far
    as it is high (the camera looking down at ~45 deg)."""
    lat, lon, alt, heading = vehicle["lat"], vehicle["lon"], vehicle["alt"], vehicle["heading"]
    h = math.radians(heading)
    if subject is None:
        ahead = max(alt, 3.0)
        subject = _offset_location(lat, lon, ahead * math.cos(h), ahead * math.sin(h))
    north, east = _ground_offset(subject[0], subject[1], lat, lon)
    away = math.hypot(north, east)
    if away < 1.0:                     # right over the subject: back away from where it faces
        un, ue = -math.cos(h), -math.sin(h)
    else:
        un, ue = north / away, east / away
    end = _offset_location(lat, lon, un * distance, ue * distance)
    end_alt = min(alt + rise, SELFIE_MAX_ALT)
    return (lat, lon, alt), (end[0], end[1], end_alt), (subject[0], subject[1], 0.0)


def vehicle_position(state=None, now=None):
    """The Solo's position from telemetry {lat, lon, alt (above home), heading}, or None if stale."""
    state = telemetry if state is None else state
    now = time.time() if now is None else now
    with state.lock:
        if now - getattr(state, "position_time", 0.0) > VEHICLE_POSITION_MAX_AGE or \
                (state.lat == 0.0 and state.lon == 0.0):
            return None
        heading = state.heading if 0.0 <= state.heading <= 360.0 else state.yaw
        return {"lat": state.lat, "lon": state.lon, "alt": state.alt_rel, "heading": heading}

# Follow (shotmanager/follow.py). The pilot's position goes to follow.py's own UDP socket,
# not the app connection: '<IIddf' type SOLO_MESSAGE_LOCATION (2), length 20, lat, lon, alt.
# follow.py reads it every 25 Hz tick and takes the pilot's speed from the step between two
# ticks divided by the time between the last two packets, so positions must arrive at about
# that rate: a 1 Hz phone fix is carried forward along its speed and heading in between.
# Altitude is always 0: the first one is "supposed to have 0 altitude", and later ones move
# the Solo up and down (phone GPS altitude is too noisy for that).
# Follow starts in Look At Me (the Solo stays put and only turns to the pilot) until the app
# sends SOLO_FOLLOW_OPTIONS_V2 ('<fii' cruise speed, look at, follow style) after the first
# position. follow.py has no timeout of its own: without new positions it keeps aiming at the
# last one, so the utility ends the shot when the phone goes quiet.
FOLLOW_SHOT = 5
SOLO_FOLLOW_PORT = 14558
SHOT_MSG_LOCATION = 2
SHOT_MSG_FOLLOW_OPTIONS_V2 = 119
FOLLOW_STYLES = {"hold": 0, "freelook": 1, "leash": 2}   # follow.py FOLLOW_PREF_*
FOLLOW_STYLE_NAMES = {"hold": "Hold Angle", "freelook": "Free Look", "leash": "Leash"}
FOLLOW_SEND_RATE = 25.0           # follow.py's tick rate (shotManagerConstants UPDATE_RATE)
FOLLOW_OPTIONS_DELAY = 1.5        # s after the first position (the 3DR app waited 3 s)
FOLLOW_FIX_MAX_AGE = 2.0          # s without a new phone fix: Follow ends / cannot start
FOLLOW_START_ACCURACY = 10.0      # m: worst phone GPS accuracy Follow starts with
FOLLOW_RUN_ACCURACY = 20.0        # m: worse than this while it runs ends it
FOLLOW_PREDICT_MAX = 1.0          # s: a fix is carried forward at most this long
FOLLOW_PREDICT_MIN_SPEED = 0.5    # m/s: slower counts as standing (GPS speed noise)
FOLLOW_MAX_PILOT_SPEED = 25.0     # m/s: a faster jump between two fixes is a GPS glitch
EARTH_RADIUS = 6378137.0


def _ground_offset(lat1, lon1, lat2, lon2):
    """(north, east) metres from point 1 to point 2 (flat earth: fine over a few hundred m)."""
    dlon = (lon2 - lon1 + 180.0) % 360.0 - 180.0
    north = math.radians(lat2 - lat1) * EARTH_RADIUS
    east = math.radians(dlon) * EARTH_RADIUS * math.cos(math.radians((lat1 + lat2) / 2.0))
    return north, east


def pack_follow_location(lat, lon):
    """One follow.py position packet (UDP 14558), altitude 0."""
    return struct.pack('<IIddf', SHOT_MSG_LOCATION, 20, lat, lon, 0.0)


class PilotLocation(object):
    """The pilot's position: the phone's GPS fixes, handed to the Cockpit page by the SoloLink
    Viewer app and posted to /api/follow/location."""
    def __init__(self):
        self.lock = threading.Lock()
        self.fix = None                   # {lat, lon, accuracy, speed, bearing, t (time.time() of the fix)}
        self.received = 0

    def report(self, data):
        """One fix: {lat, lon, accuracy (m), speed (m/s), bearing (deg), age_ms}. -> (ok, message)."""
        if not isinstance(data, dict):
            return False, "Bad position."
        lat, lon = _finite(data.get("lat")), _finite(data.get("lon"))
        accuracy = _finite(data.get("accuracy"))
        age = _finite(data.get("age_ms", 0))
        if lat is None or lon is None or not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0 \
                or (lat == 0.0 and lon == 0.0):
            return False, "Bad position."
        if accuracy is None or accuracy < 0:
            return False, "The position has no accuracy."
        if age is None or age < 0 or age > FOLLOW_FIX_MAX_AGE * 1000:
            return False, "Position too old."
        speed, bearing = _finite(data.get("speed")), _finite(data.get("bearing"))
        if speed is None or not 0.0 <= speed <= FOLLOW_MAX_PILOT_SPEED:
            speed = None
        if bearing is None or not 0.0 <= bearing <= 360.0:
            bearing = None
        t = time.time() - age / 1000.0
        with self.lock:
            last = self.fix
            if last is not None and time.time() - last["t"] < FOLLOW_FIX_MAX_AGE:
                if t <= last["t"]:
                    return False, "Position older than the last one."
                north, east = _ground_offset(last["lat"], last["lon"], lat, lon)
                jump = math.hypot(north, east) - accuracy - last["accuracy"]
                if jump > FOLLOW_MAX_PILOT_SPEED * (t - last["t"]):
                    return False, "Position jumped %.0f m: ignored (GPS glitch)." % math.hypot(north, east)
            self.fix = {"lat": lat, "lon": lon, "accuracy": accuracy, "speed": speed, "bearing": bearing, "t": t}
            self.received += 1
        return True, "ok"

    def problem(self, max_accuracy=FOLLOW_START_ACCURACY, now=None):
        """Why the position cannot be followed now, or None."""
        now = time.time() if now is None else now
        with self.lock:
            fix = self.fix
        if fix is None:
            return "no position from this phone. Open the utility in the SoloLink Viewer app " \
                   "and allow location (Solex can also run Follow)"
        if now - fix["t"] > FOLLOW_FIX_MAX_AGE:
            return "no position from the phone for %.0f s" % (now - fix["t"])
        if fix["accuracy"] > max_accuracy:
            return "the phone's GPS is only good to %.0f m (needs %.0f m or better); " \
                   "wait in the open for a better fix" % (fix["accuracy"], max_accuracy)
        return None

    def predict(self, max_accuracy=FOLLOW_RUN_ACCURACY, now=None):
        """Where the pilot is now: the last fix carried forward along its speed and heading.
        -> ((lat, lon), None) or (None, problem)."""
        now = time.time() if now is None else now
        problem = self.problem(max_accuracy, now)
        if problem:
            return None, problem
        with self.lock:
            fix = dict(self.fix)
        lat, lon = fix["lat"], fix["lon"]
        if fix["speed"] is not None and fix["bearing"] is not None and fix["speed"] >= FOLLOW_PREDICT_MIN_SPEED:
            dist = fix["speed"] * min(max(now - fix["t"], 0.0), FOLLOW_PREDICT_MAX)
            b = math.radians(fix["bearing"])
            lat += math.degrees(dist * math.cos(b) / EARTH_RADIUS)
            lon += math.degrees(dist * math.sin(b) / (EARTH_RADIUS * math.cos(math.radians(lat))))
        return (lat, lon), None

    def status(self):
        now = time.time()
        with self.lock:
            fix = self.fix
        problem = self.problem(now=now)
        return {"ready": problem is None, "problem": problem,
                "age": round(now - fix["t"], 1) if fix else None,
                "accuracy": round(fix["accuracy"], 1) if fix else None}


def pack_shot_packet(msg_type, fmt, *values):
    """One shot manager packet: '<II' header (type, value length) + struct.pack(fmt, values)."""
    value = struct.pack(fmt, *values)
    return struct.pack('<II', msg_type, len(value)) + value


def split_shot_packets(buf):
    """Complete packets in buf -> ([(type, value), ...], leftover bytes)."""
    packets = []
    while len(buf) >= 8:
        msg_type, length = struct.unpack('<II', buf[:8])
        if len(buf) < 8 + length:
            break
        packets.append((msg_type, buf[8:8 + length]))
        buf = buf[8 + length:]
    return packets, buf


class SmartShotClient(object):
    """The utility's connection to the shot manager, open only while a shot it started runs."""
    def __init__(self, host=SOLO_COPTER_IP, port=SOLO_SHOTMGR_PORT, state=None, pilot=None,
                 follow_port=SOLO_FOLLOW_PORT, position_fn=None):
        self.host = host
        self.port = port
        self.state = state                # TelemetryState for log messages (None in tests)
        self.pilot = pilot                # PilotLocation for Follow (None: Follow cannot start)
        self.follow_port = follow_port
        self.position_fn = position_fn    # () -> the Solo's position for Selfie (vehicle_position)
        self.follow_style = "hold"
        self.selfie = dict(SELFIE_DEFAULTS)
        self.lock = threading.Lock()
        self.send_lock = threading.Lock() # the HTTP thread and the Follow sender both write to sock
        self.sock = None
        self.current_shot = APP_SHOT_NONE
        self.starting = False
        self.detail = ""                  # what the running shot is doing / waits for (Multipoint)
        self.mp_points = {}               # Multipoint: index -> (lat, lon, alt) from SOLO_SPLINE_POINT
        self.mp_play_time = None          # Multipoint: when PLAY came; attach once the points are in

    def _log(self, text, severity=6):
        print("[smartshot] %s" % text)
        if self.state is not None:
            with self.state.lock:
                self.state.add_message(text, severity)

    def status(self):
        with self.lock:
            shot = self.current_shot if self.sock is not None else APP_SHOT_NONE
            return {"shot": shot, "name": SMART_SHOT_NAMES.get(shot, ""), "starting": self.starting,
                    "follow_style": self.follow_style, "selfie": dict(self.selfie),
                    "detail": self.detail if shot != APP_SHOT_NONE else ""}

    def _set_detail(self, text, severity=6):
        with self.lock:
            self.detail = text
        self._log(text, severity)

    def set_selfie(self, settings):
        """{distance, rise (m), speed (m/s)}: any of them, for the next Selfie. -> (ok, message)."""
        if not isinstance(settings, dict):
            return False, "Selfie settings: say distance, rise and speed."
        new = {}
        for key, (lo, hi) in SELFIE_LIMITS.items():
            if key in settings:
                v = _finite(settings[key])
                if v is None or not lo <= v <= hi:
                    return False, "Selfie %s must be %g to %g." % (key, lo, hi)
                new[key] = v
        with self.lock:
            self.selfie.update(new)
            s = dict(self.selfie)
        return True, "Selfie: %.0f m out, %.0f m up, %.0f m/s." % (s["distance"], s["rise"], s["speed"])

    def _plan_selfie(self):
        """-> ({path, speed, phone}, None) or (None, why not)."""
        pos = self.position_fn() if self.position_fn is not None else None
        if pos is None:
            return None, "no position from the Solo (is the telemetry link up?)"
        if pos["alt"] < SELFIE_MIN_ALT:
            return None, "fly the Solo up first (it is %.1f m above home)" % pos["alt"]
        subject = None
        if self.pilot is not None and self.pilot.problem() is None:
            subject = self.pilot.predict()[0]
        with self.lock:
            s = dict(self.selfie)
        return {"path": selfie_path(pos, subject, s["distance"], s["rise"]), "speed": s["speed"],
                "phone": subject is not None, "distance": s["distance"], "rise": s["rise"]}, None

    def _send(self, sock, packet):
        with self.send_lock:
            sock.sendall(packet)

    def _read(self, sock, buf, timeout):
        """Wait up to timeout for packets. -> (packets, buf, closed)."""
        deadline = time.time() + timeout
        while True:
            packets, buf = split_shot_packets(buf)
            left = deadline - time.time()
            if packets or left <= 0:
                return packets, buf, False
            r, _, _ = select.select([sock], [], [], left)
            if not r:
                continue
            try:
                data = sock.recv(1024)
            except (socket.error, OSError):
                data = b""
            if not data:
                return [], buf, True
            buf += data

    def start_shot(self, shot_id, app_ip=None, armed=True):
        """Start a Smart Shot. app_ip: another app on the shot manager. -> (ok, message)."""
        name = SMART_SHOT_NAMES.get(shot_id)
        reason = dict((s[0], s[2]) for s in SMART_SHOTS).get(shot_id)
        if name is None:
            return False, "Unknown Smart Shot: %s" % shot_id
        if reason:
            return False, "%s %s. Start it from Solex." % (name, reason)
        with self.lock:
            if self.starting:
                return False, "A Smart Shot is already starting."
            if self.sock is not None:
                return False, "%s is running. End it first (End Shot, or Fly on the Controller)." % \
                    SMART_SHOT_NAMES.get(self.current_shot, "A Smart Shot")
            if app_ip:
                return False, "Solex (or another app) at %s is connected to the Solo's shot manager. " \
                    "Start the shot from that app." % app_ip
            if not armed:
                return False, "Smart Shots start only while the Solo is armed and flying."
            if shot_id == FOLLOW_SHOT:
                problem = self.pilot.problem() if self.pilot is not None else "no position from the phone"
                if problem:
                    return False, "Follow cannot start: %s." % problem
            self.starting = True
            self.detail = ""
            self.mp_points = {}
            self.mp_play_time = None
        sock = None
        try:
            selfie = None
            if shot_id == SELFIE_SHOT:
                selfie, problem = self._plan_selfie()
                if problem:
                    return False, "Selfie cannot start: %s." % problem
            try:
                sock = socket.create_connection((self.host, self.port), SHOT_CONNECT_TIMEOUT)
            except (socket.error, OSError) as e:
                return False, "Could not reach the Solo's shot manager (%s)." % e
            sock.setblocking(0)
            # the shot manager greets a new app with the current shot, or hangs up if it has one
            packets, buf, closed = self._read(sock, b"", SHOT_CONNECT_TIMEOUT)
            if closed:
                return False, "The shot manager is busy with another app (Solex?). Start the shot from that app."
            if not packets:
                return False, "The shot manager did not answer."
            sock.sendall(pack_shot_packet(SHOT_MSG_SET_CURRENT_SHOT, '<i', shot_id))
            deadline = time.time() + SHOT_REPLY_TIMEOUT
            while time.time() < deadline:
                packets, buf, closed = self._read(sock, buf, deadline - time.time())
                if closed:
                    return False, "The shot manager closed the connection."
                for msg_type, value in packets:
                    if msg_type == SHOT_MSG_SHOT_ERROR and len(value) >= 4:
                        code = struct.unpack('<I', value[:4])[0]
                        return False, "%s did not start: %s." % (name, SHOT_ERRORS.get(code, "error %d" % code))
                    if msg_type == SHOT_MSG_GET_CURRENT_SHOT and len(value) >= 4:
                        if struct.unpack('<i', value[:4])[0] == shot_id:
                            with self.lock:
                                self.sock = sock
                                self.current_shot = shot_id
                            held, sock = sock, None       # the reader thread owns it now
                            t = threading.Thread(target=self._reader, args=(held, buf))
                            t.daemon = True
                            t.start()
                            self._log("Smart Shot started: %s" % name, 5)
                            if shot_id == SELFIE_SHOT:
                                return self._fly_selfie(held, selfie)
                            if shot_id == MULTIPOINT_SHOT:
                                text = "Multipoint started: fly to each point of the cable and press A on the " \
                                       "Controller to record it. B records the last point, and the Solo then " \
                                       "attaches to the cable there; the right stick flies along it."
                                self._set_detail(text, 5)
                                return True, text
                            if shot_id == FOLLOW_SHOT:
                                t = threading.Thread(target=self._follow_sender, args=(held,))
                                t.daemon = True
                                t.start()
                                return True, "Follow started: the Solo turns to you, then follows (%s). " \
                                    "Pause on the Controller: look at me only, A: follow again. " \
                                    "Fly ends it." % FOLLOW_STYLE_NAMES[self.follow_style]
                            return True, "%s started. Fly it with the Controller; Fly ends it." % name
            return False, "%s did not start: no answer from the shot manager." % name
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            with self.lock:
                self.starting = False

    def end_shot(self):
        """Ask the shot manager to end the shot the utility started. -> (ok, message)."""
        with self.lock:
            sock = self.sock
        if sock is None:
            return False, "No Smart Shot started from the utility is running. Press Fly on the Controller."
        try:
            self._send(sock, pack_shot_packet(SHOT_MSG_SET_CURRENT_SHOT, '<i', APP_SHOT_NONE))
        except (socket.error, OSError) as e:
            self._disconnect(sock)
            return False, "Could not send End Shot (%s). Press Fly on the Controller." % e
        return True, "End Shot sent."

    def _fly_selfie(self, sock, selfie):
        """Selfie is running: send its path (start, end, look at) and the speed that flies it."""
        try:
            for lat, lon, alt in selfie["path"]:
                self._send(sock, pack_shot_packet(SHOT_MSG_LOCATION, '<ddf', lat, lon, alt))
            self._send(sock, pack_shot_packet(SHOT_MSG_SHOT_OPTIONS, '<f', selfie["speed"]))
        except (socket.error, OSError) as e:
            self.end_shot()
            return False, "Selfie: could not send the path (%s). Press Fly on the Controller." % e
        rise = selfie["path"][1][2] - selfie["path"][0][2]
        text = "Selfie: the Solo flies %.0f m away and %.0f m up at %.0f m/s, looking at %s, then comes back. " \
               "Pause on the Controller stops it; Fly ends it." % (
                   selfie["distance"], rise, selfie["speed"],
                   "you (the phone's position)" if selfie["phone"] else "the spot straight ahead of it")
        self._set_detail(text, 5)
        return True, text

    def _multipoint_packet(self, sock, msg_type, value):
        """What the shot manager tells the app during Multipoint."""
        if msg_type == SHOT_MSG_SPLINE_POINT and len(value) >= 44:
            index, lat, lon, alt = struct.unpack('<hfIddffffh', value[:44])[2:6]
            with self.lock:
                self.mp_points[index] = (lat, lon, alt)
                playing = self.mp_play_time is not None
            if not playing:
                self._set_detail("Multipoint: point %d recorded. A records another; B records the last "
                                 "one and attaches to the cable." % (index + 1))
        elif msg_type == SHOT_MSG_SPLINE_PLAY:
            with self.lock:
                self.mp_points = {}       # every point comes again now
                self.mp_play_time = time.time()
            self._set_detail("Multipoint: cable made, attaching...")
        elif msg_type == SHOT_MSG_SPLINE_RECORD:
            with self.lock:
                self.mp_points = {}
                self.mp_play_time = None
            self._set_detail("Multipoint: no cable could be made from those points (it needs two, at least "
                             "2.5 m apart). Record them again: A records, B finishes.", 4)
        elif msg_type == SHOT_MSG_SPLINE_ATTACH:
            self._set_detail("Multipoint: on the cable. The right stick flies along it; Fly ends the shot.", 5)

    def _multipoint_attach_if_due(self, sock):
        """Once PLAY's points are in, attach at the last one: where B left the Solo."""
        with self.lock:
            due = self.mp_play_time is not None and time.time() - self.mp_play_time >= MULTIPOINT_ATTACH_DELAY
            index = max(self.mp_points) if due and self.mp_points else None
            if index is not None:
                self.mp_play_time = None
        if index is None:
            return
        self._send(sock, pack_shot_packet(SHOT_MSG_SPLINE_ATTACH, '<I', index))
        self._set_detail("Multipoint: flying onto the cable at point %d..." % (index + 1))

    def _send_follow_options(self, sock, style):
        """SOLO_FOLLOW_OPTIONS_V2: no cruise, not Look At Me, the follow style."""
        self._send(sock, pack_shot_packet(SHOT_MSG_FOLLOW_OPTIONS_V2, '<fii', 0.0, 0, FOLLOW_STYLES[style]))

    def set_follow_style(self, style):
        """hold / leash / freelook: for the next Follow, and the running one. -> (ok, message)."""
        if style not in FOLLOW_STYLES:
            return False, "Unknown follow style: %s" % style
        with self.lock:
            self.follow_style = style
            sock = self.sock if self.current_shot == FOLLOW_SHOT else None
        name = FOLLOW_STYLE_NAMES[style]
        if sock is None:
            return True, "Follow style: %s." % name
        try:
            self._send_follow_options(sock, style)
        except (socket.error, OSError) as e:
            return False, "Could not change the follow style (%s)." % e
        return True, "Following: %s." % name

    def _follow_sender(self, sock):
        """While Follow runs: the pilot's position to follow.py FOLLOW_SEND_RATE times a second and,
        once it has positions, the follow style. Ends the shot when the phone's position is lost."""
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        started = time.time()
        options_sent = False
        period = 1.0 / FOLLOW_SEND_RATE
        next_send = started
        try:
            while True:
                with self.lock:
                    if self.sock is not sock or self.current_shot != FOLLOW_SHOT:
                        return
                    style = self.follow_style
                pos, problem = self.pilot.predict()
                if pos is None:
                    self._log("Follow ended: %s." % problem, 4)
                    self.end_shot()
                    return
                udp.sendto(pack_follow_location(pos[0], pos[1]), (self.host, self.follow_port))
                if not options_sent and time.time() - started >= FOLLOW_OPTIONS_DELAY:
                    self._send_follow_options(sock, style)
                    options_sent = True
                next_send = max(next_send + period, time.time() - period)   # no burst after a stall
                time.sleep(max(0.0, next_send - time.time()))
        except Exception as e:
            print("[smartshot] follow sender error: %s" % e)
            self.end_shot()
        finally:
            udp.close()

    def _disconnect(self, sock):
        with self.lock:
            if self.sock is not sock:
                return False
            name = SMART_SHOT_NAMES.get(self.current_shot, "Smart Shot")
            self.sock = None
            self.current_shot = APP_SHOT_NONE
        try:
            sock.close()
        except Exception:
            pass
        self._log("Smart Shot ended: %s" % name, 5)
        return True

    def _reader(self, sock, buf):
        """Hold the connection while the shot runs; hang up when the shot manager ends it."""
        try:
            while True:
                with self.lock:
                    waiting = self.mp_play_time is not None
                packets, buf, closed = self._read(sock, buf, 0.1 if waiting else 1.0)
                if closed:
                    break
                for msg_type, value in packets:
                    if msg_type == SHOT_MSG_SHOT_ERROR and len(value) >= 4:
                        code = struct.unpack('<I', value[:4])[0]
                        self._log("Smart Shot error: %s" % SHOT_ERRORS.get(code, "error %d" % code), 4)
                    elif msg_type == SHOT_MSG_GET_CURRENT_SHOT and len(value) >= 4:
                        shot = struct.unpack('<i', value[:4])[0]
                        if shot == APP_SHOT_NONE:
                            self._disconnect(sock)
                            return
                        with self.lock:
                            if self.sock is sock:
                                self.current_shot = shot
                    elif msg_type in (SHOT_MSG_SPLINE_RECORD, SHOT_MSG_SPLINE_PLAY, SHOT_MSG_SPLINE_POINT,
                                      SHOT_MSG_SPLINE_ATTACH):
                        self._multipoint_packet(sock, msg_type, value)
                self._multipoint_attach_if_due(sock)
                with self.lock:
                    if self.sock is not sock:
                        return
        except Exception as e:
            print("[smartshot] reader error: %s" % e)
        self._disconnect(sock)


# ---------------------------------------------------------------------------
# Precision Landing
# The Cockpit's pad finder (static/padfinder.js) looks for the printed landing pad in the live
# video and posts every sighting here; it goes straight on to the Cube as LANDING_TARGET.
# ArduPilot's own precision landing then uses it in LAND, RTL and SmartRTL, and Precision
# Loiter in Fly (Loiter). Needs PLND_ENABLED=1, PLND_TYPE=1 (MAVLink) and a Cube reboot.
# The Solo has no rangefinder, so every sighting carries the distance (from the pad's size).
# ---------------------------------------------------------------------------
PRECLAND_MAX_AGE_MS = 300         # an older sighting is not sent (PLND_LAG is at most 0.25 s)
PRECLAND_SENDING_SECS = 1.0       # ArduPilot drops a target after 1 s without a sighting
PRECLAND_MAX_ANGLE = 1.4          # rad off the camera axis; no lens on the Solo sees further
PRECLAND_MIN_DISTANCE = 0.2       # m
PRECLAND_MAX_DISTANCE = 60.0      # m
PRECLAND_PARAMS = ("PLND_ENABLED", "PLND_TYPE", "PLND_LAG")
# The video reaches the Cockpit ~0.4 s after the GoPro saw it. ArduPilot makes up for PLND_LAG
# of that (at most 0.25 s); the rest is made up here: each sighting is moved on by the Solo's
# velocity (and turn) over the delay the Cube doesn't cover, so Precision Loiter doesn't chase
# where the pad was.
PRECLAND_CUBE_LAG_DEFAULT = 0.25  # s: PLND_LAG from the Precision Landing preset
NOTE_MAX_PER_SEC = 5              # PrecisionLanding.note(): Cockpit log lines a second
NOTE_MAX_LEN = 300                # ... characters each
PRECLAND_MAX_DELAY = 1.5          # s: a longer video delay is refused
PRECLAND_VEL_MAX_AGE = 1.0        # s: older velocity isn't used to move a sighting on
# /api/precland/check: while something downloads the Cube's whole parameter list (an app, the
# Parameters tab), a single PARAM_REQUEST_READ is answered 4-5 s late, and repeating it only adds
# to the queue. So wait longer, ask again less often, and use a PLND_ value already seen on the
# link in the last few minutes (the parameter list download passes them too).
PRECLAND_CHECK_TIMEOUT = 8.0      # s
PRECLAND_CHECK_RESEND = 2.5       # s between requests
PRECLAND_CHECK_MAX_AGE = 600.0    # s


def _finite(value):
    """float(value), or None for anything that is not a finite number."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def predict_landing_target(angle_x, angle_y, distance, vel_ned, yaw_deg, yaw_rate_deg, secs):
    """A sighting from secs ago, moved on to now: the Solo has since flown vel_ned * secs (m/s
    north, east, down) and turned yaw_rate_deg * secs. Angles and distance as LANDING_TARGET
    carries them in MAV_FRAME_LOCAL_FRD (level, turned with the heading). -> (angle_x, angle_y, distance)."""
    if secs <= 0:
        return angle_x, angle_y, distance
    # where the pad was: forward, right, down from the Solo (as ArduPilot reads the angles)
    u = (-math.tan(angle_y), math.tan(angle_x), 1.0)
    n = math.sqrt(u[0] * u[0] + u[1] * u[1] + 1.0)
    f, r, d = u[0] / n * distance, u[1] / n * distance, u[2] / n * distance
    y = math.radians(yaw_deg)
    vn, ve, vd = vel_ned
    f -= (vn * math.cos(y) + ve * math.sin(y)) * secs
    r -= (-vn * math.sin(y) + ve * math.cos(y)) * secs
    d = max(0.1, d - vd * secs)
    # turned right by t: what was ahead is now to the left
    t = math.radians(yaw_rate_deg * secs)
    f, r = f * math.cos(t) + r * math.sin(t), -f * math.sin(t) + r * math.cos(t)
    return math.atan2(r, d), math.atan2(-f, d), math.sqrt(f * f + r * r + d * d)


def precland_param_report(values):
    """Is the Cube set up for precision landing? values: {param: value or None}
    as read from the Cube. -> {"ready": bool, "message": str}."""
    enabled = values.get("PLND_ENABLED")
    ptype = values.get("PLND_TYPE")
    if enabled is None:
        return {"ready": False, "message": "Could not read PLND_ENABLED from the Cube. Is it connected?"}
    if int(enabled) != 1:
        return {"ready": False, "message": "Precision landing is off on the Cube: apply the Precision Landing "
                                           "preset (Parameters tab), then reboot the Cube."}
    if ptype is None or int(ptype) != 1:
        return {"ready": False, "message": "PLND_TYPE must be 1 (MAVLink): apply the Precision Landing preset "
                                           "(Parameters tab), then reboot the Cube."}
    return {"ready": True, "message": "The Cube is set up for precision landing (PLND_TYPE 1, lag %ss). "
                                      "If you just changed it, reboot the Cube once." %
                                      ("?" if values.get("PLND_LAG") is None else round(values["PLND_LAG"], 2))}


class PrecisionLanding(object):
    """Pad sightings -> LANDING_TARGET, plus the camera-down and Precision Loiter commands."""
    def __init__(self, client, state=None):
        self.client = client              # LiveMAVLinkClient
        self.state = state                # TelemetryState for log messages (None in tests)
        self.lock = threading.Lock()
        self.sent = 0
        self.last_sent_time = 0.0
        self.last_distance = None
        self.seen = False                 # a sighting went out within PRECLAND_SENDING_SECS
        self.source = "pad"               # what the last sighting was: "pad" / "spot" (takeoff spot)
        self.cube_lag = PRECLAND_CUBE_LAG_DEFAULT   # PLND_LAG as last read from the Cube
        self._note_time = 0.0             # note(): the current second, and lines in it
        self._last_check = None           # check_report(): (time, values, report) the Cube last gave
        self._note_count = 0
        self.lead = 0.0                   # s the last sighting was moved on (video delay - PLND_LAG)
        self.loiter = None                # last Precision Loiter request: True / False / None (never sent)
        self.camera = None                # last camera request: "down" / "paddle" / None
        self._rate_count = 0
        self._rate_time = time.time()
        self.rate = 0.0

    def _log(self, text, severity=6):
        print("[precland] %s" % text)
        if self.state is not None:
            with self.state.lock:
                self.state.add_message(text, severity)

    def check_report(self, values):
        """precland_param_report() for /api/precland/check, remembering the last answer the Cube
        gave: when a later read fails (the Cube busy in flight), that answer is kept rather than
        "Could not read", which only shows when the Cube has never answered since the server started."""
        report = precland_param_report(values)
        now = time.time()
        with self.lock:
            if values.get("PLND_ENABLED") is not None:
                self._last_check = (now, values.copy(), report)
                return report
            last = self._last_check
        if last is None:
            return report
        age = now - last[0]
        kept = dict(last[2])
        kept["message"] = "%s (as read %d min ago; the Cube didn't answer just now)" % (
            last[2]["message"].rstrip("."), int(age // 60)) if age >= 60 else last[2]["message"]
        kept["stale_secs"] = int(age)
        return kept

    def note(self, data):
        """A line from the Cockpit for the Solo's log (the takeoff spot's climb pictures and, once a
        second, what its looks found on the way down). data: {text, show}. show: also put it in the
        Cockpit's messages. At most NOTE_MAX_PER_SEC lines a second, NOTE_MAX_LEN characters each.
        -> (ok, message)"""
        if not isinstance(data, dict):
            return False, "Bad note."
        text = data.get("text")
        if not isinstance(text, basestring if sys.version_info[0] < 3 else str):
            return False, "Bad note."
        # plain ASCII only: the Solo's Python 2 log can't take anything else
        text = "".join(c if 32 <= ord(c) < 127 else ("" if ord(c) < 32 else "?") for c in text)
        text = text.strip()[:NOTE_MAX_LEN]
        if not text:
            return False, "Empty note."
        now = time.time()
        with self.lock:
            if now - self._note_time >= 1.0:
                self._note_time = now
                self._note_count = 0
            if self._note_count >= NOTE_MAX_PER_SEC:
                return False, "Too many notes."
            self._note_count += 1
        if data.get("show"):
            self._log(text, 6)
        else:
            print("[precland] %s" % text)
        return True, "noted"

    def set_cube_lag(self, value):
        """PLND_LAG as read from the Cube (None: unknown, keep the last)."""
        v = _finite(value)
        if v is not None and 0.0 <= v <= 1.0:
            self.cube_lag = v

    def _move_on(self, ax, ay, dist, delay):
        """The sighting moved on by the part of the video delay the Cube doesn't make up for."""
        lead = delay - self.cube_lag
        if lead <= 0 or self.state is None:
            return ax, ay, dist, 0.0
        with self.state.lock:
            if time.time() - self.state.position_time > PRECLAND_VEL_MAX_AGE:
                return ax, ay, dist, 0.0
            vel, yaw, yaw_rate = self.state.vel_ned, self.state.yaw, self.state.yaw_rate
        ax, ay, dist = predict_landing_target(ax, ay, dist, vel, yaw, yaw_rate, lead)
        return ax, ay, dist, lead

    def report_target(self, data):
        """One sighting from the pad finder or the takeoff spot finder: {angle_x, angle_y (rad),
        distance (m), size (rad), age_ms, delay_s (how old the video frame is: the video delay
        plus age_ms), source: "pad" / "spot"}. -> (ok, message)."""
        if not isinstance(data, dict):
            return False, "Bad sighting."
        ax, ay, dist = _finite(data.get("angle_x")), _finite(data.get("angle_y")), _finite(data.get("distance"))
        size = _finite(data.get("size"))
        age = _finite(data.get("age_ms", 0))
        if ax is None or ay is None or dist is None or age is None:
            return False, "Bad sighting."
        if abs(ax) > PRECLAND_MAX_ANGLE or abs(ay) > PRECLAND_MAX_ANGLE:
            return False, "Pad angle out of range."
        if not PRECLAND_MIN_DISTANCE <= dist <= PRECLAND_MAX_DISTANCE:
            return False, "Pad distance out of range."
        if age > PRECLAND_MAX_AGE_MS:
            return False, "Sighting too old."
        delay = _finite(data.get("delay_s", 0))
        if delay is None or not 0 <= delay <= PRECLAND_MAX_DELAY:
            return False, "Bad video delay."
        if size is None or size < 0 or size > math.pi:
            size = 0.0
        ax, ay, dist, lead = self._move_on(ax, ay, dist, delay)
        if not PRECLAND_MIN_DISTANCE <= dist <= PRECLAND_MAX_DISTANCE:
            return False, "Pad distance out of range."
        self.client.send_landing_target(ax, ay, dist, size, size)
        source = "spot" if data.get("source") == "spot" else "pad"
        now = time.time()
        with self.lock:
            found = not self.seen or source != self.source
            self.seen = True
            self.source = source
            self.sent += 1
            self.last_sent_time = now
            self.last_distance = dist
            self.lead = lead
            self._rate_count += 1
        if found:
            self._log("%s found, %.1f m away: sending it to the Cube" %
                      ("Takeoff spot" if source == "spot" else "Landing pad", dist), 5)
        return True, "sent"

    def status(self):
        now = time.time()
        with self.lock:
            lost = self.seen and now - self.last_sent_time > PRECLAND_SENDING_SECS
            if lost:
                self.seen = False
            if now - self._rate_time >= 1.0:
                self.rate = round(self._rate_count / (now - self._rate_time), 1)
                self._rate_count = 0
                self._rate_time = now
            st = {"sending": self.seen, "rate": self.rate if self.seen else 0.0, "sent": self.sent,
                  "distance": round(self.last_distance, 2) if self.seen and self.last_distance else None,
                  "loiter": self.loiter, "camera": self.camera, "source": self.source,
                  "lead": round(self.lead, 2), "cube_lag": round(self.cube_lag, 2)}
        if lost:
            self._log("%s lost: nothing sent to the Cube now" %
                      ("Takeoff spot" if st["source"] == "spot" else "Landing pad"), 4)
        return st

    def set_camera(self, down):
        """down=True: gimbal straight down (MAVLink targeting). False: back to the Controller's paddle.
        Moving the paddle also takes the gimbal back (ArduPilot switches to RC targeting)."""
        if down:
            self.client.send_command_long(MAV_CMD_DO_MOUNT_CONTROL,
                                          [-90.0, 0.0, 0.0, 0.0, 0.0, 0.0, MAV_MOUNT_MODE_MAVLINK_TARGETING])
            # a SIYI A8 Mini goes back to 1x: the finders read the height from the pad's size
            gimbal_camera.zoom_wide_if_siyi()
        else:
            self.client.send_command_long(MAV_CMD_DO_MOUNT_CONTROL,
                                          [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, MAV_MOUNT_MODE_RC_TARGETING])
        with self.lock:
            self.camera = "down" if down else "paddle"
        self._log("Camera: straight down" if down else "Camera: back on the Controller's paddle", 6)
        return True, ("Camera pointed straight down. Moving the gimbal paddle takes it back." if down
                      else "The gimbal paddle controls the camera again.")

    def set_precision_loiter(self, on):
        """ArduPilot's Precision Loiter aux function (39) over MAVLink: high = on, low = off."""
        self.client.send_command_long(MAV_CMD_DO_AUX_FUNCTION, [AUX_FUNC_PRECISION_LOITER, 2 if on else 0])
        with self.lock:
            self.loiter = bool(on)
        self._log("Precision Loiter %s" % ("on" if on else "off"), 5)
        return True, ("Precision Loiter on: Fly holds over the pad while it is seen; the sticks still move the Solo."
                      if on else "Precision Loiter off.")


# ---------- RTK base corrections ----------
# The SoloLink Viewer app reads RTCM3 from a GNSS base receiver on the phone's USB port (u-blox,
# set up beforehand in u-center: survey-in or a fixed position) and hands whole RTCM frames to the
# page (window.soloViewerRtcm). The Cockpit posts them to /api/rtk/rtcm about once a second, and
# every frame goes to the Cube as GPS_RTCM_DATA (233) through telem_forwarder (127.0.0.1:14560) --
# the same thing Mission Planner's RTK inject does. ArduPilot hands it to its GPS (GPS_INJECT_TO).
# Packed by hand, MAVLink 1: the Solo's pymavlink may be too old to know GPS_RTCM_DATA.
GPS_RTCM_DATA_MSGID = 233
GPS_RTCM_DATA_CRC_EXTRA = 35
RTCM_FRAGMENT_LEN = 180             # GPS_RTCM_DATA data field
RTCM_MAX_FRAGMENTS = 4              # ArduPilot puts a frame back together from at most 4 fragments
RTCM_MAX_FRAME = RTCM_FRAGMENT_LEN * RTCM_MAX_FRAGMENTS
RTK_MAX_FRAMES_PER_POST = 200
RTK_MAX_POST_BYTES = 65536          # decoded RTCM per post (a base sends about 1-2 KB a second)
RTK_STALE_SECS = 5.0                # no corrections for this long: the Cockpit warns
RTK_RATE_WINDOW = 10.0              # bytes per second over this many seconds
RTK_TYPES_WINDOW = 30.0             # message types seen in the last 30 s
WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)


def rtcm_crc24q(data):
    """CRC-24Q of RTCM3 (polynomial 0x1864CFB) over bytes/bytearray."""
    crc = 0
    for b in bytearray(data):
        crc ^= b << 16
        for _ in range(8):
            crc <<= 1
            if crc & 0x1000000:
                crc ^= 0x1864CFB
    return crc & 0xFFFFFF


def rtcm_check_frame(frame):
    """One whole RTCM3 frame (0xD3, 10-bit length, payload, CRC-24Q) -> (message type, None)
    or (None, reason)."""
    frame = bytearray(frame)
    if len(frame) < 6 or frame[0] != 0xD3:
        return None, "not an RTCM3 frame"
    length = ((frame[1] & 0x03) << 8) | frame[2]
    if len(frame) != length + 6:
        return None, "wrong length"
    crc = (frame[-3] << 16) | (frame[-2] << 8) | frame[-1]
    if rtcm_crc24q(frame[:-3]) != crc:
        return None, "bad checksum"
    if length < 2:
        return None, "empty message"
    return (frame[3] << 4) | (frame[4] >> 4), None


def pack_gps_rtcm_data(flags, data):
    """GPS_RTCM_DATA payload: flags, len, data[180] (zero-padded)."""
    data = bytes(bytearray(data))
    return struct.pack('<BB', flags & 0xFF, len(data)) + data + b'\x00' * (RTCM_FRAGMENT_LEN - len(data))


def rtcm_to_payloads(frame, seq):
    """GPS_RTCM_DATA payloads for one RTCM frame, the way ArduPilot puts them back together
    (AP_GPS::handle_gps_rtcm_fragment). flags bit 0 = fragmented, bits 1-2 = fragment number,
    bits 3-7 = sequence number of the frame. A fragment shorter than 180 bytes is the last one,
    so a fragmented frame that is an exact multiple of 180 gets an empty last fragment."""
    frame = bytearray(frame)
    seq = (seq & 0x1F) << 3
    if len(frame) <= RTCM_FRAGMENT_LEN:
        return [pack_gps_rtcm_data(seq, frame)]
    if len(frame) > RTCM_MAX_FRAME:
        return []
    chunks = [frame[i:i + RTCM_FRAGMENT_LEN] for i in range(0, len(frame), RTCM_FRAGMENT_LEN)]
    if len(chunks[-1]) == RTCM_FRAGMENT_LEN and len(chunks) < RTCM_MAX_FRAGMENTS:
        chunks.append(bytearray())
    return [pack_gps_rtcm_data(0x01 | (i << 1) | seq, c) for i, c in enumerate(chunks)]


def _rtcm_bits(payload, start, count, signed=False):
    """count bits from bit start (big-endian, as RTCM packs them)."""
    v = 0
    for i in range(start, start + count):
        v = (v << 1) | ((payload[i >> 3] >> (7 - (i & 7))) & 1)
    if signed and v & (1 << (count - 1)):
        v -= 1 << count
    return v


def ecef_to_lla(x, y, z):
    """WGS84 ECEF (m) -> (lat deg, lon deg, height m)."""
    lon = math.atan2(y, x)
    p = math.sqrt(x * x + y * y)
    if p < 1e-6:
        return (90.0 if z >= 0 else -90.0), 0.0, abs(z) - WGS84_A * (1.0 - WGS84_F)
    lat = math.atan2(z, p * (1.0 - WGS84_E2))
    h = 0.0
    for _ in range(8):
        n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * math.sin(lat) ** 2)
        h = p / math.cos(lat) - n
        lat = math.atan2(z, p * (1.0 - WGS84_E2 * n / (n + h)))
    return math.degrees(lat), math.degrees(lon), h


def rtcm_base_position(frame):
    """Base antenna position from an RTCM 1005/1006 frame -> {lat, lon, alt} or None."""
    frame = bytearray(frame)
    mtype, err = rtcm_check_frame(frame)
    if err or mtype not in (1005, 1006):
        return None
    payload = frame[3:-3]
    if len(payload) < 19:
        return None
    x = _rtcm_bits(payload, 34, 38, True) * 0.0001
    y = _rtcm_bits(payload, 74, 38, True) * 0.0001
    z = _rtcm_bits(payload, 114, 38, True) * 0.0001
    if abs(x) + abs(y) + abs(z) < 1000.0:
        return None                     # survey-in not finished: the base sends zeros
    lat, lon, h = ecef_to_lla(x, y, z)
    return {"lat": round(lat, 8), "lon": round(lon, 8), "alt": round(h, 2)}


# =============================================================================
# SIYI A8 Mini in place of the Solo gimbal (optional). ArduPilot's own SIYI driver runs it
# (MNT1_TYPE 8 on SERIAL4, CAM1_TYPE 4, see the "SIYI A8 Mini" preset), so the paddle, CAMERA
# DOWN and the Smart Shots keep aiming it with the usual mount commands. The Cockpit's CAMERA
# row adds the A8's zoom, photo, record and center through ArduPilot's standard camera commands.
# Nothing here is sent unless the Cube reports MNT1_TYPE 8, so a stock Solo is never affected.
# =============================================================================
SIYI_MNT1_TYPE = 8
# Camera gimbals the CAMERA row works with, by MNT1_TYPE. Zoom, photo, record and center are
# ArduPilot's standard camera commands, so another camera gimbal is one more entry here (plus its
# preset). resolutions: the recording heights the test Cube firmware can set on it (empty: no RES).
CAMERA_GIMBALS = {
    SIYI_MNT1_TYPE: {"name": "SIYI", "preset": "SIYI A8 Mini", "resolutions": (1080, 1440, 2160),
                     "zoom_hint": True},
}
GIMBAL_PARAMS = ("MNT1_TYPE", "CAM1_TYPE")
GIMBAL_CHECK_TIMEOUT = 6.0        # s
GIMBAL_CHECK_RESEND = 2.0         # s between requests
GIMBAL_CHECK_MAX_AGE = 600.0      # s: a value seen this recently counts without asking again
MAV_CMD_SET_CAMERA_ZOOM = 531
MAV_CMD_IMAGE_START_CAPTURE = 2000
MAV_CMD_VIDEO_START_CAPTURE = 2500
MAV_CMD_VIDEO_STOP_CAPTURE = 2501
# Recording resolution: only with a Cube firmware that adds it to ArduPilot's SIYI driver.
# The CubeSolo "crr" builds (4.7.3 backport and 4.8.0-dev) have RC aux function 188 "Camera Recording
# Resolution", run from here with MAV_CMD_DO_AUX_FUNCTION: low 1080p, middle 2K (1440p), high 4K.
AUX_FUNC_CAMERA_RECORDING_RESOLUTION = 188
RESOLUTION_SWITCH_POS = {1080: 0, 1440: 1, 2160: 2}
# The first test firmware (arducopter_CubeSolo_4.7.3_siyi_res) used MAV_CMD_USER_1 as "change camera
# setting" (param1 setting, param2 value, param3 camera 0 = primary); tried when aux 188 is refused.
MAV_CMD_CAMERA_CHANGE_SETTING = 31010
CAMERA_SETTING_RECORDING_RESOLUTION = 3
GIMBAL_RESOLUTIONS = (720, 1080, 1440, 2160)   # every height the firmware knows (CameraSetting 3)
ZOOM_TYPE_CONTINUOUS = 1          # -1 zoom out, 0 stop, 1 zoom in
ZOOM_TYPE_RANGE = 2               # 0..100 % of the zoom range
GIMBAL_ZOOM_STEPS = {"in": 1.0, "out": -1.0, "stop": 0.0}
GIMBAL_ACK_TIMEOUT = 0.8          # s to wait for the Cube's COMMAND_ACK
MAV_RESULT_ACCEPTED = 0
GIMBAL_ZOOM_REFUSED = {
    3: "The Cube says it has no zoom camera (unsupported). Check CAM1_TYPE is 4 (Mount) and that the Cube "
       "has found the A8 (reboot the Cube with the A8 powered).",
    4: "The Cube could not send the zoom to the A8 (failed). Check the A8's UART wiring on SERIAL4.",
    2: "The Cube is busy and refused the zoom (denied). Try again."}
# The A8 Mini's digital zoom does nothing while it records in 4K (ArduPilot developer rmackay9 on
# discuss.ardupilot.org); in 1080p or 2K it works.
GIMBAL_ZOOM_HINT = " If the picture doesn't change, set the A8's recording to 1080p or 2K in SIYI's app: " \
                   "its zoom is off in 4K."


def gimbal_param_report(values):
    """{MNT1_TYPE, CAM1_TYPE} read from the Cube -> what the Cockpit shows.
    camera: the CAMERA row is offered (MNT1_TYPE is in CAMERA_GIMBALS); ready: the camera buttons
    also work (CAM1_TYPE 4); resolutions: what RES offers; siyi: it is the SIYI driver (the A8's lens)."""
    mnt = values.get("MNT1_TYPE")
    cam = values.get("CAM1_TYPE")
    if mnt is None:
        return {"camera": False, "siyi": False, "ready": False, "resolutions": [],
                "message": "Could not read the gimbal setup from the Cube."}
    mnt = int(round(mnt))
    gimbal = CAMERA_GIMBALS.get(mnt)
    if gimbal is None:
        return {"camera": False, "siyi": False, "ready": False, "mnt1_type": mnt, "resolutions": [],
                "message": "No camera gimbal set up (MNT1_TYPE %d)." % mnt}
    report = {"camera": True, "siyi": mnt == SIYI_MNT1_TYPE, "mnt1_type": mnt, "name": gimbal["name"],
              "resolutions": list(gimbal["resolutions"])}
    if cam is None or int(round(cam)) != 4:
        report.update(ready=False, message="%s gimbal set up, but CAM1_TYPE is not 4 (Mount): photo, record and "
                      "zoom won't work. Apply the %s preset and reboot the Cube." % (gimbal["name"], gimbal["preset"]))
    else:
        report.update(ready=True, message="%s: zoom, photo, record and center are ready." % gimbal["preset"])
    return report


class GimbalCamera(object):
    """The Cockpit's CAMERA row for a camera gimbal in CAMERA_GIMBALS (a SIYI A8 Mini so far):
    zoom, photo, record, center, and the recording resolution where the gimbal has it."""

    def __init__(self, client, state=None):
        self.client = client
        self.state = state
        self.lock = threading.Lock()
        self.gimbal = None                # last answer from the Cube: its CAMERA_GIMBALS entry, or None
        self.siyi = False                 # ... and it is the SIYI driver
        self.recording = False            # what the Cockpit last asked for (the A8 itself isn't asked)
        self._last_check = None           # (time, report)

    def _log(self, text, severity=6):
        print("[gimbal] %s" % text)
        if self.state is not None:
            with self.state.lock:
                self.state.add_message(text, severity)

    def check_report(self, values):
        """gimbal_param_report() for /api/camera/check. A failed read keeps the last answer the
        Cube gave (the Cube may be busy in flight)."""
        report = gimbal_param_report(values)
        now = time.time()
        with self.lock:
            if values.get("MNT1_TYPE") is not None:
                self.siyi = bool(report.get("siyi"))
                self.gimbal = CAMERA_GIMBALS.get(report.get("mnt1_type")) if report.get("camera") else None
                self._last_check = (now, report)
            elif self._last_check is not None:
                report = dict(self._last_check[1])
                report["stale_secs"] = int(now - self._last_check[0])
            report["recording"] = self.recording
        # only the test Cube firmware reports it; None (the Cockpit shows a dash) until it does
        report["resolution"] = getattr(self.state, "camera_resolution", None) if self.state is not None else None
        return report

    def _require_siyi(self):
        """None when a camera gimbal is set up, else why the camera buttons can't work."""
        with self.lock:
            if self.gimbal is not None:
                return None
        return "No camera gimbal set up: apply the SIYI A8 Mini preset on the Parameters tab and reboot the Cube."

    def zoom(self, how):
        """how: in / out (zoom while held) / stop / wide (all the way out)."""
        err = self._require_siyi()
        if err:
            return False, err
        how = str(how).strip().lower()
        if how == "wide":
            sent = time.time()
            self.client.send_command_long(MAV_CMD_SET_CAMERA_ZOOM, [ZOOM_TYPE_RANGE, 0.0, 0.0])
            result = self._ack(MAV_CMD_SET_CAMERA_ZOOM, sent)
            if result is not None and result != MAV_RESULT_ACCEPTED:
                return False, ("The Cube refused 1x (result %d): hold ZOOM out instead. " % result) + \
                    GIMBAL_ZOOM_REFUSED.get(result, "")
            return True, "Zoom: all the way out."
        if how not in GIMBAL_ZOOM_STEPS:
            return False, "Zoom: say in, out, stop or wide."
        sent = time.time()
        self.client.send_command_long(MAV_CMD_SET_CAMERA_ZOOM, [ZOOM_TYPE_CONTINUOUS, GIMBAL_ZOOM_STEPS[how], 0.0])
        done = {"in": "Zooming in.", "out": "Zooming out.", "stop": "Zoom stopped."}[how]
        if how == "stop":
            return True, done
        result = self._ack(MAV_CMD_SET_CAMERA_ZOOM, sent)
        if result is not None and result != MAV_RESULT_ACCEPTED:
            msg = GIMBAL_ZOOM_REFUSED.get(result, "The Cube refused the zoom (result %d)." % result)
            self._log("Camera: zoom refused by the Cube (result %d)" % result, 4)
            return False, msg
        with self.lock:
            hint = bool(self.gimbal and self.gimbal.get("zoom_hint"))
        return True, done + (GIMBAL_ZOOM_HINT if hint else "")

    def _ack(self, command, since):
        """The Cube's COMMAND_ACK result, or None (no answer, or a client that can't tell)."""
        wait = getattr(self.client, "wait_command_ack", None)
        if wait is None:
            return None
        return wait(command, since, GIMBAL_ACK_TIMEOUT)

    def zoom_wide_if_siyi(self):
        """For the pad and spot finders (CAMERA DOWN): 1x on a SIYI A8 Mini, nothing otherwise."""
        with self.lock:
            siyi = self.siyi
        if siyi:
            self.client.send_command_long(MAV_CMD_SET_CAMERA_ZOOM, [ZOOM_TYPE_RANGE, 0.0, 0.0])
        return siyi

    def set_resolution(self, height):
        """Recording resolution by its height, from the gimbal's CAMERA_GIMBALS resolutions. Needs the
        test Cube firmware; stock ArduPilot answers "unsupported". The Cube confirms on the message bar."""
        err = self._require_siyi()
        if err:
            return False, err
        with self.lock:
            gimbal = self.gimbal or {}
        allowed = tuple(gimbal.get("resolutions") or ())
        if not allowed:
            return False, "The %s gimbal has no resolution setting here." % gimbal.get("name", "camera")
        try:
            height = int(height)
        except (TypeError, ValueError):
            height = 0
        if height not in allowed:
            return False, "Resolution: pick %s." % ", ".join(str(h) for h in allowed)
        name = "4K" if height == 2160 else ("2K" if height == 1440 else "%dp" % height)
        sent = time.time()
        self.client.send_command_long(MAV_CMD_DO_AUX_FUNCTION,
                                      [AUX_FUNC_CAMERA_RECORDING_RESOLUTION, float(RESOLUTION_SWITCH_POS[height])])
        result = self._ack(MAV_CMD_DO_AUX_FUNCTION, sent)
        if result is not None and result != MAV_RESULT_ACCEPTED:
            # no aux 188 on this firmware: the first test firmware's MAV_CMD_USER_1 instead
            sent = time.time()
            self.client.send_command_long(MAV_CMD_CAMERA_CHANGE_SETTING,
                                          [CAMERA_SETTING_RECORDING_RESOLUTION, float(height), 0.0])
            legacy = self._ack(MAV_CMD_CAMERA_CHANGE_SETTING, sent)
            if (legacy == 3 or legacy is None) and result == 4:
                return False, ("The Cube could not set %s (aux 188 failed). Check the A8 is connected and "
                               "powered (CAM1_TYPE 4, reboot after the SIYI preset); if it still fails, this "
                               "Cube firmware lacks the SIYI recording-resolution feature (the crr builds have "
                               "it)." % name)
            if legacy == 3 or legacy is None:
                return False, ("This Cube firmware can't change the camera's resolution: it needs a CubeSolo "
                               "build with SIYI recording resolution (the crr test firmware, RC option 188). "
                               "Set it in SIYI's app instead.")
            result = legacy
        if result is not None and result != MAV_RESULT_ACCEPTED:
            return False, "The Cube could not ask the camera for %s (result %d)." % (name, result)
        self._log("Camera: recording resolution %s requested" % name, 6)
        hint = " Zoom does not work in 4K." if height == 2160 and gimbal.get("zoom_hint") else ""
        return True, ("Asked the camera to record in %s. The Cube confirms it on the message bar "
                      "(\"Mount1: recording %dp\")." % (name, height)) + hint

    def photo(self):
        err = self._require_siyi()
        if err:
            return False, err
        # camera id 0 (all), no interval, 1 picture
        self.client.send_command_long(MAV_CMD_IMAGE_START_CAPTURE, [0.0, 0.0, 1.0, 0.0])
        self._log("Camera: photo", 6)
        return True, "Photo taken."

    def record(self, on):
        err = self._require_siyi()
        if err:
            return False, err
        if on:
            self.client.send_command_long(MAV_CMD_VIDEO_START_CAPTURE, [0.0, 0.0])
        else:
            self.client.send_command_long(MAV_CMD_VIDEO_STOP_CAPTURE, [0.0])
        with self.lock:
            self.recording = bool(on)
        self._log("Camera: recording started" if on else "Camera: recording stopped", 6)
        return True, ("Recording." if on else "Recording stopped.")

    def center(self):
        """Level and straight ahead (MAVLink targeting). Moving the paddle takes the gimbal back."""
        err = self._require_siyi()
        if err:
            return False, err
        self.client.send_command_long(MAV_CMD_DO_MOUNT_CONTROL,
                                      [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, MAV_MOUNT_MODE_MAVLINK_TARGETING])
        return True, "Camera centered: level, straight ahead. Moving the gimbal paddle takes it back."


# =========================================================================
# GoPro in the stock Solo gimbal (HERO3+ Black, HERO4 Silver, HERO4 Black). The gimbal talks to the
# GoPro over HeroBus and answers GOPRO_* MAVLink messages; the utility sends them straight to the
# gimbal over its own telemetry link (the shot manager takes one app only, so Solex keeps it).
# The Cockpit's GOPRO row shows only while the gimbal reports a GoPro (GOPRO_HEARTBEAT).
# =========================================================================
GOPRO_CMD_CAPTURE_MODE = 1
GOPRO_CMD_SHUTTER = 2
GOPRO_CMD_BATTERY = 3
GOPRO_CMD_MODEL = 4
GOPRO_CMD_VIDEO_SETTINGS = 5
GOPRO_STATUS_TEXT = {0: "No GoPro in the gimbal.", 1: "This GoPro can't be controlled through the gimbal (no HeroBus).",
                     2: "GoPro connected.", 3: "The GoPro reported an error: power it off and on."}
GOPRO_STATUS_CONNECTED = 2
GOPRO_HEARTBEAT_SECS = 3.0        # no GOPRO_HEARTBEAT this long: the gimbal (or the stock gimbal) is gone
GOPRO_FLAG_RECORDING = 1
GOPRO_MODE_VIDEO = 0
GOPRO_MODE_PHOTO = 1
GOPRO_MODE_NAMES = {0: "VIDEO", 1: "PHOTO", 2: "BURST", 3: "TIME LAPSE", 4: "MULTI-SHOT", 5: "PLAYBACK",
                    6: "SETUP", 255: "?"}
GOPRO_MODELS = {1: "HERO3+ Silver", 2: "HERO3+ Black", 3: "HERO4 Silver", 4: "HERO4 Black"}
GOPRO_REQUEST_TIMEOUT = 1.5       # s for the gimbal's answer (it asks the GoPro over HeroBus)
GOPRO_MODE_SWITCH_SECS = 4.0      # s for the heartbeat to show a new capture mode
GOPRO_REFRESH_SECS = 30.0         # battery and video settings are read again this often
# GOPRO_RESOLUTION: (name, short name for the HDMI overlay)
GOPRO_RESOLUTIONS = {0: ("480p", "480"), 1: ("720p", "720"), 2: ("960p", "960"), 3: ("1080p", "1080"),
                     4: ("1440p", "1440"), 5: ("2.7K 17:9", "2.7K"), 6: ("2.7K", "2.7K"), 7: ("2.7K 4:3", "2.7K"),
                     8: ("4K", "4K"), 9: ("4K 17:9", "4K"), 10: ("720p SuperView", "720S"),
                     11: ("1080p SuperView", "1080S"), 12: ("2.7K SuperView", "2.7KS"), 13: ("4K SuperView", "4KS")}
# GOPRO_FRAME_RATE value -> fps
GOPRO_FPS = {0: 12, 1: 15, 2: 24, 3: 25, 4: 30, 5: 48, 6: 50, 7: 60, 8: 80, 9: 90, 10: 100, 11: 120, 12: 240,
             13: 12.5}
GOPRO_FPS_VALUE = dict((v, k) for k, v in GOPRO_FPS.items())
GOPRO_FOV_NAMES = {0: "Wide", 1: "Medium", 2: "Narrow"}
GOPRO_TV_PAL = 1                  # GOPRO_VIDEO_SETTINGS_FLAGS bit: 0 NTSC, 1 PAL
# NTSC frame rates per resolution for each model (GoPro's published video modes). With PAL the
# camera shows 25/50/100 in place of 30/60/120. The GoPro refuses a mode it doesn't have, and the
# Cockpit then says so; these lists only keep the choices sensible.
GOPRO_MODES = {
    2: {8: (15,), 9: (12,), 6: (30, 24), 5: (24,), 4: (48, 30, 24), 3: (60, 48, 30, 24), 11: (48, 30),
        2: (100, 48), 1: (120, 60), 10: (100, 60), 0: (240,)},                                   # HERO3+ Black
    3: {8: (15,), 6: (30, 24), 4: (48, 30, 24), 3: (60, 48, 30, 24), 11: (48, 30), 2: (60, 48),
        1: (120, 60, 30), 10: (60,)},                                                             # HERO4 Silver
    4: {8: (30, 24), 9: (24,), 6: (60, 48, 30, 24), 7: (30,), 4: (80, 60, 48, 30, 24),
        3: (120, 90, 60, 48, 30, 24), 11: (80, 60, 48, 30), 2: (120, 60), 1: (240, 120, 60, 30),
        10: (120, 60)},                                                                           # HERO4 Black
}
GOPRO_PAL_FPS = {30: 25, 60: 50, 120: 100}
# fields of view per resolution: 1080p and 720p have all three, 2.7K wide and medium, the rest wide
GOPRO_FOVS = {3: (0, 1, 2), 1: (0, 1, 2), 6: (0, 1), 5: (0, 1), 7: (0, 1)}
GOPRO_RES_ORDER = (8, 9, 13, 6, 5, 7, 12, 4, 3, 11, 2, 1, 10, 0)


def gopro_fps_list(model, res, pal=False):
    """Frame rates (as numbers) offered for this resolution; unknown model: HERO4 Black's list."""
    table = GOPRO_MODES.get(model) or GOPRO_MODES[4]
    rates = table.get(res, ())
    if pal:
        rates = tuple(GOPRO_PAL_FPS.get(r, r) for r in rates if r not in (90, 240, 80))
    return list(rates)


def gopro_video_options(model, pal=False):
    """[{res, name, fps: [...], fov: [...]}] for the Cockpit's GoPro settings, best first."""
    table = GOPRO_MODES.get(model) or GOPRO_MODES[4]
    out = []
    for res in GOPRO_RES_ORDER:
        if res not in table:
            continue
        fps = gopro_fps_list(model, res, pal)
        if not fps:
            continue
        out.append({"res": res, "name": GOPRO_RESOLUTIONS[res][0], "fps": fps,
                    "fov": [{"value": f, "name": GOPRO_FOV_NAMES[f]} for f in GOPRO_FOVS.get(res, (0,))]})
    return out


def gopro_video_name(video, short=False):
    """{res, fps, fov} -> '2.7K 30 Wide' (short: '2.7K' for the HDMI overlay), '' while unknown."""
    if not video:
        return ""
    names = GOPRO_RESOLUTIONS.get(video.get("res"))
    if not names:
        return ""
    if short:
        return names[1]
    fps = video.get("fps")
    text = names[0]
    if fps:
        text += " %s" % (("%g" % fps) if isinstance(fps, float) else fps)
    fov = GOPRO_FOV_NAMES.get(video.get("fov"))
    if fov:
        text += " " + fov
    return text


class GoProCamera(object):
    """The Cockpit's GOPRO row: photo, record, photo/video mode and the video settings."""

    def __init__(self, client, state=None):
        self.client = client
        self.state = state
        self.lock = threading.Lock()          # guards the fields below
        self.request_lock = threading.Lock()  # one GoPro request at a time (the gimbal queues badly)
        self.model = None                     # GOPRO_MODEL value, once read
        self.battery = None                   # % once read
        self.video = None                     # {"res", "fps" (number), "fov", "flags"} once read
        self._last_read = 0.0
        self._was_connected = False

    def _log(self, text, severity=6):
        print("[gopro] %s" % text)
        if self.state is not None:
            with self.state.lock:
                self.state.add_message(text, severity)

    def heartbeat(self):
        """(status, capture_mode, recording) from the last GOPRO_HEARTBEAT, or None when none is fresh."""
        lock = self.state.lock if self.state is not None else threading.Lock()
        with lock:
            hb = getattr(self.client, "gopro_heartbeat", None)
        if not hb or time.time() - hb[3] > GOPRO_HEARTBEAT_SECS:
            return None
        return hb[0], hb[1], bool(hb[2] & GOPRO_FLAG_RECORDING)

    def connected(self):
        hb = self.heartbeat()
        return hb is not None and hb[0] == GOPRO_STATUS_CONNECTED

    @property
    def recording(self):
        hb = self.heartbeat()
        return bool(hb and hb[0] == GOPRO_STATUS_CONNECTED and hb[2])

    def status(self):
        """What the Cockpit shows (sent with every telemetry poll)."""
        hb = self.heartbeat()
        if hb is None:
            return {"present": False}
        status, mode, rec = hb
        with self.lock:
            model, battery, video = self.model, self.battery, dict(self.video) if self.video else None
        pal = bool(video and video.get("flags", 0) & GOPRO_TV_PAL)
        out = {"present": True, "connected": status == GOPRO_STATUS_CONNECTED,
               "message": GOPRO_STATUS_TEXT.get(status, "GoPro status %d." % status),
               "mode": mode, "mode_name": GOPRO_MODE_NAMES.get(mode, "MODE %d" % mode), "recording": rec,
               "model": model, "model_name": GOPRO_MODELS.get(model, ""), "battery": battery,
               "video": video, "video_name": gopro_video_name(video), "pal": pal}
        if status == GOPRO_STATUS_CONNECTED:
            out["options"] = gopro_video_options(model, pal)
        return out

    def _request(self, kind, cmd, value=None):
        """One GoPro get/set, waiting for the gimbal's answer. -> (status, value) or None (no answer)."""
        with self.request_lock:
            since = time.time()
            if kind == "get":
                self.client.send_gopro_get(cmd)
            else:
                self.client.send_gopro_set(cmd, value)
            return self.client.wait_gopro_answer(kind, cmd, since, GOPRO_REQUEST_TIMEOUT)

    def read_details(self):
        """Model, battery and video settings from the GoPro (the background refresh)."""
        if not self.connected():
            return False
        with self.lock:
            need_model = self.model is None
        if need_model:
            got = self._request("get", GOPRO_CMD_MODEL)
            if got and got[0] == 0:
                with self.lock:
                    self.model = got[1][0]
                if got[1][0] == 1:
                    self._log("GoPro: a HERO3+ Silver can't be controlled through the Solo gimbal", 4)
                else:
                    self._log("GoPro: %s connected" % GOPRO_MODELS.get(got[1][0], "model %d" % got[1][0]), 6)
        got = self._request("get", GOPRO_CMD_BATTERY)
        if got and got[0] == 0:
            with self.lock:
                self.battery = got[1][0]
        self.read_video()
        with self.lock:
            self._last_read = time.time()
        return True

    def read_video(self):
        got = self._request("get", GOPRO_CMD_VIDEO_SETTINGS)
        if got and got[0] == 0:
            res, rate, fov, flags = got[1]
            with self.lock:
                self.video = {"res": res, "fps": GOPRO_FPS.get(rate), "fov": fov, "flags": flags}
            return True
        return False

    def tick(self):
        """Called about once a second: read the details when a GoPro appears and every GOPRO_REFRESH_SECS."""
        now_connected = self.connected()
        if not now_connected:
            if self._was_connected:
                with self.lock:
                    self.model = self.battery = self.video = None
            self._was_connected = False
            return
        with self.lock:
            due = not self._was_connected or time.time() - self._last_read > GOPRO_REFRESH_SECS
        self._was_connected = True
        if due:
            self.read_details()

    def _require(self):
        hb = self.heartbeat()
        if hb is None:
            return "No GoPro: the stock Solo gimbal isn't reporting one. Check the GoPro is on and seated."
        if hb[0] != GOPRO_STATUS_CONNECTED:
            return GOPRO_STATUS_TEXT.get(hb[0], "The GoPro isn't ready.")
        return None

    def _set_mode(self, mode):
        """Capture mode, waiting until the heartbeat shows it. -> None or why it failed."""
        hb = self.heartbeat()
        if hb and hb[1] == mode:
            return None
        if hb and hb[2]:
            return "Stop recording first."
        got = self._request("set", GOPRO_CMD_CAPTURE_MODE, [mode])
        if got is not None and got[0] != 0:
            return "The GoPro refused %s mode." % GOPRO_MODE_NAMES.get(mode, mode).lower()
        deadline = time.time() + GOPRO_MODE_SWITCH_SECS
        while time.time() < deadline:
            hb = self.heartbeat()
            if hb and hb[1] == mode:
                return None
            time.sleep(0.1)
        return "The GoPro didn't switch to %s mode. Try again." % GOPRO_MODE_NAMES.get(mode, mode).lower()

    def set_mode(self, how):
        err = self._require()
        if err:
            return False, err
        mode = {"video": GOPRO_MODE_VIDEO, "photo": GOPRO_MODE_PHOTO}.get(str(how).strip().lower())
        if mode is None:
            return False, "Mode: say video or photo."
        err = self._set_mode(mode)
        if err:
            return False, err
        return True, "GoPro in %s mode." % GOPRO_MODE_NAMES[mode].lower()

    def photo(self):
        err = self._require()
        if err:
            return False, err
        err = self._set_mode(GOPRO_MODE_PHOTO)
        if err:
            return False, err
        got = self._request("set", GOPRO_CMD_SHUTTER, [1])
        if got is not None and got[0] != 0:
            return False, "The GoPro refused the photo (card full or missing?)."
        self._log("GoPro: photo", 6)
        return True, "Photo taken." if got is not None else "Photo sent (the gimbal didn't confirm)."

    def record(self, on):
        err = self._require()
        if err:
            return False, err
        if on:
            err = self._set_mode(GOPRO_MODE_VIDEO)
            if err:
                return False, err
        got = self._request("set", GOPRO_CMD_SHUTTER, [1 if on else 0])
        if got is not None and got[0] != 0:
            return False, ("The GoPro refused to record (card full or missing?)." if on
                           else "The GoPro refused to stop recording.")
        # the heartbeat's recording flag is the GoPro's own answer
        deadline = time.time() + 2.0
        while time.time() < deadline and self.recording != bool(on):
            time.sleep(0.1)
        if self.recording != bool(on):
            return False, ("The GoPro didn't start recording." if on else "The GoPro is still recording.")
        self._log("GoPro: recording started" if on else "GoPro: recording stopped", 6)
        return True, "Recording." if on else "Recording stopped."

    def set_video(self, settings):
        """{res, fps, fov}: any of them (the rest stay as the GoPro has them). -> (ok, message)."""
        err = self._require()
        if err:
            return False, err
        if self.recording:
            return False, "Stop recording first."
        if not isinstance(settings, dict):
            return False, "Video settings: send res, fps and fov."
        with self.lock:
            current = dict(self.video) if self.video else None
            model = self.model
        if current is None:
            if not self.read_video():
                return False, "Could not read the GoPro's video settings. Try again."
            with self.lock:
                current = dict(self.video)
        try:
            res = int(settings.get("res", current["res"]))
            fps = float(settings.get("fps", current["fps"] or 0))
            fov = int(settings.get("fov", current["fov"]))
        except (TypeError, ValueError):
            return False, "Video settings: res, fps and fov must be numbers."
        fps = int(fps) if fps == int(fps) else fps
        pal = bool(current.get("flags", 0) & GOPRO_TV_PAL)
        if res not in GOPRO_RESOLUTIONS:
            return False, "Unknown resolution."
        allowed = gopro_fps_list(model, res, pal)
        if fps not in allowed:
            # a new resolution keeps the nearest frame rate it has
            if not allowed:
                return False, "This GoPro has no %s." % GOPRO_RESOLUTIONS[res][0]
            fps = min(allowed, key=lambda r: abs(r - fps))
        if fov not in GOPRO_FOVS.get(res, (0,)):
            fov = 0
        rate = GOPRO_FPS_VALUE.get(fps)
        if rate is None:
            return False, "Unknown frame rate."
        want = {"res": res, "fps": fps, "fov": fov, "flags": current.get("flags", 0)}
        got = self._request("set", GOPRO_CMD_VIDEO_SETTINGS, [res, rate, fov, want["flags"]])
        name = gopro_video_name(want)
        if got is not None and got[0] != 0:
            self.read_video()
            return False, "The GoPro refused %s." % name
        if not self.read_video():
            with self.lock:
                self.video = want
        self._log("GoPro: video %s" % name, 6)
        return True, "GoPro video: %s." % name


class GoProPoller(threading.Thread):
    """Keeps the GoPro's model, battery and video settings fresh while the link is up."""

    def __init__(self, gopro):
        super(GoProPoller, self).__init__()
        self.daemon = True
        self.gopro = gopro

    def run(self):
        while True:
            try:
                if mavlink_wanted():
                    self.gopro.tick()
            except Exception as e:  # never let the GoPro poll hurt the utility
                print("[gopro] %s" % e)
            time.sleep(1.0)


class RtkCorrections(object):
    """RTCM corrections from the phone's USB base, sent on to the Cube as GPS_RTCM_DATA."""
    def __init__(self, send_payload=None):
        self.lock = threading.Lock()
        self.send_payload = send_payload    # payload bytes -> None; raises/returns False when not sent
        self.seq = 0
        self.frames = 0                     # frames sent to the Cube
        self.bytes = 0
        self.rejected = 0                   # frames refused (bad checksum, too long, link paused)
        self.last_error = ""
        self.last_time = 0.0                # time.time() of the last frame sent
        self.recent = []                    # (time, bytes) for the rate
        self.types = {}                     # message type -> time last seen
        self.base = None                    # {lat, lon, alt} from 1005/1006
        self.app = {}                       # what the Viewer app says about the base (state, device)
        self.app_time = 0.0

    def report(self, data, now=None):
        """One post from the Cockpit: {"frames": [base64 RTCM frame, ...], "app": {...}} -> (ok, message)."""
        now = time.time() if now is None else now
        if not isinstance(data, dict):
            return False, "Bad RTCM post."
        app = data.get("app")
        if isinstance(app, dict):
            clean = {}
            for k in ("state", "device", "message"):
                v = app.get(k)
                if isinstance(v, (str, type(u""))):
                    clean[k] = v[:120]
            with self.lock:
                self.app = clean
                self.app_time = now
        frames = data.get("frames", [])
        if not isinstance(frames, list) or len(frames) > RTK_MAX_FRAMES_PER_POST:
            return False, "Bad RTCM post."
        decoded = []
        total = 0
        for f in frames:
            try:
                raw = bytearray(base64.b64decode(f))
            except Exception:
                raw = None
            if raw is None:
                self._reject("a frame was not base64")
                continue
            total += len(raw)
            if total > RTK_MAX_POST_BYTES:
                return False, "Too much RTCM in one post."
            decoded.append(raw)
        sent = 0
        for raw in decoded:
            if self._send_frame(raw, now):
                sent += 1
        if decoded and not sent:
            return False, self.last_error or "No RTCM frame could be sent."
        return True, "%d RTCM frame%s sent to the Cube." % (sent, "" if sent == 1 else "s")

    def _reject(self, why):
        with self.lock:
            self.rejected += 1
            self.last_error = why

    def _send_frame(self, raw, now):
        mtype, err = rtcm_check_frame(raw)
        if err:
            self._reject("RTCM frame refused: %s" % err)
            return False
        if len(raw) > RTCM_MAX_FRAME:
            self._reject("RTCM %d message too long for GPS_RTCM_DATA (%d bytes)" % (mtype, len(raw)))
            return False
        with self.lock:
            seq = self.seq
            self.seq = (self.seq + 1) & 0x1F
        try:
            for payload in rtcm_to_payloads(raw, seq):
                if self.send_payload is None or self.send_payload(payload) is False:
                    self._reject("The Cube link is busy (firmware or calibration); corrections paused")
                    return False
        except Exception as e:
            self._reject("Could not send to the Cube: %s" % e)
            return False
        pos = rtcm_base_position(raw) if mtype in (1005, 1006) else None
        with self.lock:
            self.frames += 1
            self.bytes += len(raw)
            self.last_time = now
            self.recent.append((now, len(raw)))
            cut = now - RTK_RATE_WINDOW
            while self.recent and self.recent[0][0] < cut:
                self.recent.pop(0)
            self.types[mtype] = now
            if pos is not None:
                self.base = pos
        return True

    def status(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            age = (now - self.last_time) if self.last_time else None
            cut = now - RTK_RATE_WINDOW
            recent = sum(n for t, n in self.recent if t >= cut)
            types = sorted(t for t, seen in self.types.items() if now - seen <= RTK_TYPES_WINDOW)
            app = dict(self.app) if now - self.app_time <= RTK_STALE_SECS * 2 else {}
            return {
                "active": age is not None and age <= RTK_STALE_SECS,
                "age_s": round(age, 1) if age is not None else None,
                "frames": self.frames,
                "bytes": self.bytes,
                "rate_bps": int(round(recent / RTK_RATE_WINDOW)),
                "types": types,
                "rejected": self.rejected,
                "last_error": self.last_error,
                "base": dict(self.base) if self.base else None,
                "app": app,
            }


def _send_rtcm_payload(payload):
    """One GPS_RTCM_DATA to the Cube. False while flash_mgr or calibration holds the link."""
    if getattr(mav_client, 'paused', False) or _flash_running():
        return False
    mav_client.send_packet(mav_client.build_mavlink_v1_packet(GPS_RTCM_DATA_MSGID, payload, GPS_RTCM_DATA_CRC_EXTRA))
    return True


# Global singletons
telemetry = TelemetryState()
mav_client = LiveMAVLinkClient(telemetry)
video_manager = SoloVideoManager()
pilot_location = PilotLocation()
rtk_corrections = RtkCorrections(send_payload=_send_rtcm_payload)
smart_shots = SmartShotClient(state=telemetry, pilot=pilot_location, position_fn=vehicle_position)
precland = PrecisionLanding(mav_client, state=telemetry)
gimbal_camera = GimbalCamera(mav_client, state=telemetry)
gopro = GoProCamera(mav_client, state=telemetry)
gopro_poller = GoProPoller(gopro)
_started = False


def _flash_running():
    """True while flash_mgr is flashing (only checked if flash_mgr is loaded; never imported here)."""
    fm = sys.modules.get("flash_mgr")
    try:
        return bool(fm is not None and fm.flash_engine.is_flashing)
    except Exception:
        return False


_last_demand = [0.0]
_keepalive_fns = []


def note_demand():
    """A browser is using telemetry (called by /api/telemetry, /api/status, actions)."""
    _last_demand[0] = time.time()


def add_keepalive(fn):
    """fn() -> True keeps the MAVLink link up without a browser (e.g. the home Wi-Fi arm
    interlock must keep seeing the armed state while the Controller is on home Wi-Fi)."""
    _keepalive_fns.append(fn)


def mavlink_wanted():
    if time.time() - _last_demand[0] < MAVLINK_IDLE_SECS:
        return True
    for fn in list(_keepalive_fns):
        try:
            if fn():
                return True
        except Exception:
            pass
    return False


# ---------------------------------------------------------------------------
# Extras for the controller's HDMI telemetry overlay (hdmi_osd, see controller_mgr)
# MAVLink1 on the controller doesn't carry the camera state, so twice a second the
# recording state and resolution go to hdmi_osd as one small UDP text packet:
#   rec=0|1;res=4K|2K|1080p;rect=<seconds recording>;cpu=<Solo CPU deg C>;msg=<short message>
# (the rec/res part only while a camera is known; cpu= feeds the CPU temperature panel,
# hdmi_osd 0.8+, older versions ignore it). Nothing listens when the overlay isn't
# installed; the packets are then dropped.
# ---------------------------------------------------------------------------
OSD_FEED_ADDR = ("10.1.1.1", 14591)


def _osd_res_name(height):
    if not height:
        return ""
    return "4K" if height == 2160 else ("2K" if height == 1440 else "%dp" % height)


class OsdFeed(threading.Thread):
    PERIOD = 0.5
    CPU_TEMP_FILE = "/sys/class/thermal/thermal_zone0/temp"   # i.MX6 CPU, millidegrees C

    def __init__(self, camera, state, gopro=None):
        super(OsdFeed, self).__init__()
        self.daemon = True
        self.camera = camera
        self.gopro = gopro                # a GoPro in the stock gimbal wins over the SIYI row's state
        self.state = state
        self.msg = ""
        self.msg_until = 0
        self._rec_since = None
        self._errors = 0
        self.cpu_temp_file = self.CPU_TEMP_FILE
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def cpu_temp(self):
        """The Solo's CPU temperature in deg C, or None where there is none."""
        if not self.cpu_temp_file:
            return None
        try:
            with open(self.cpu_temp_file, "r") as f:
                v = float(f.read().strip())
        except (IOError, OSError, ValueError):
            return None
        if v > 1000:
            v = v / 1000.0
        return v if -40 < v < 150 else None

    def show(self, text, secs=5):
        """Put a short message on the HDMI overlay for a few seconds."""
        self.msg = text.replace(";", ",")[:60]
        self.msg_until = time.time() + secs

    def packet(self):
        now = time.time()
        gopro = self.gopro.status() if self.gopro is not None else {}
        if gopro.get("connected"):
            # the GoPro's own recording flag; PHOTO in photo mode, else its video resolution
            rec = bool(gopro.get("recording"))
            res = "PHOTO" if gopro.get("mode") == GOPRO_MODE_PHOTO else gopro_video_name(gopro.get("video"), short=True)
        else:
            rec = bool(getattr(self.camera, "recording", False))
            res = _osd_res_name(getattr(self.state, "camera_resolution", None))
        if rec and self._rec_since is None:
            self._rec_since = now
        if not rec:
            self._rec_since = None
        cpu = self.cpu_temp()
        if not rec and not res and now >= self.msg_until and cpu is None:
            return None
        parts = []
        if rec or res or now < self.msg_until:
            parts += ["rec=%d" % rec, "res=%s" % res]
        if rec:
            parts.append("rect=%d" % int(now - self._rec_since))
        if cpu is not None:
            parts.append("cpu=%.0f" % cpu)
        if now < self.msg_until:
            parts.append("msg=%s" % self.msg)
        return ";".join(parts)

    def run(self):
        while True:
            try:
                p = self.packet()
                if p:
                    self.sock.sendto(p.encode("utf-8"), OSD_FEED_ADDR)
            except Exception as e:  # never let the overlay feed hurt the utility
                self._errors += 1
                if self._errors <= 3:
                    print("[osd_feed] %s" % e)
            time.sleep(self.PERIOD)


osd_feed = OsdFeed(gimbal_camera, telemetry, gopro)


def start_services():
    """Start telemetry and video receiver background threads."""
    global _started
    if not _started:
        mav_client.start()
        video_manager.start()
        try:
            osd_feed.start()
        except Exception as e:
            print("[osd_feed] not started: %s" % e)
        try:
            gopro_poller.start()
        except Exception as e:
            print("[gopro] poller not started: %s" % e)
        _started = True


def get_telemetry_dict(msgs_since=None):
    """Current telemetry. msgs_since=None: legacy payload (message log included 3x).
    msgs_since=<int>: the log is sent once, as mavlink_messages, and only when it changed
    since that messages_seq (null otherwise) -- what the Cockpit HUD's 10 Hz poll uses."""
    d = telemetry.to_dict()
    d["smart_shot"] = smart_shots.status()
    d["pilot"] = pilot_location.status()
    d["precland"] = precland.status()
    d["rtk"] = rtk_corrections.status()
    d["gopro"] = gopro.status()
    if msgs_since is not None:
        log = d.pop("mavlink_messages", None)
        d.pop("messages", None)
        d.get("status", {}).pop("messages", None)
        changed = msgs_since != 'none' and msgs_since != d.get("messages_seq")
        d["mavlink_messages"] = log if changed else None
    return d


def get_video_status():
    """Return dictionary of video pipeline status."""
    return video_manager.get_status()


# Last version the Cube itself reported over MAVLink. An EMPTY file means "the Cube was
# just flashed; its version is not known until it reports again".
CUBE_VERSION_RECORD = "/log/solowebutility_cube_version"
PIX_VERSION_FILE = "/PIX_VERSION"   # written by Open Solo's pixhawk.py at boot only
_VERSION_NUM = re.compile(r"(\d+\.\d+(?:\.\d+)?)")


def _remember_cube_version(version):
    """Persist the live version (only written when it changes)."""
    try:
        old = None
        if os.path.exists(CUBE_VERSION_RECORD):
            with open(CUBE_VERSION_RECORD, "r") as f:
                old = f.read().strip()
        if old != version:
            with open(CUBE_VERSION_RECORD, "w") as f:
                f.write(version + "\n")
    except Exception:
        pass


def invalidate_cube_version():
    """Call right before the Cube is flashed: forget every known version until the Cube reports."""
    try:
        with telemetry.lock:
            telemetry.cube_version = None
    except Exception:
        pass
    try:
        with open(CUBE_VERSION_RECORD, "w") as f:
            f.write("")
    except Exception:
        pass


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except Exception:
        return None


CUBE_VERSION_FRESH_SECS = 90.0     # the link re-asks every 60 s while it is up


def get_cube_version(wake=True):
    """'ArduCopter x.y.z' as installed on the Cube, or "" while it is not known.
    1. The Cube's own answer, if it confirmed it in the last CUBE_VERSION_FRESH_SECS.
    2. Otherwise wake the MAVLink link (wake=True, e.g. the page's status poll) so the Cube is
       asked again within seconds, and meanwhile show the NEWER of: the last live answer (our
       record) and /PIX_VERSION (Open Solo, written at boot). An empty record (Cube just flashed)
       means unknown, so a /PIX_VERSION from before the flash is never shown."""
    try:
        with telemetry.lock:
            live, live_t = telemetry.cube_version, getattr(telemetry, "cube_version_time", 0.0)
        if live and time.time() - live_t < CUBE_VERSION_FRESH_SECS:
            return "ArduCopter %s" % live
    except Exception:
        pass
    if wake:
        note_demand()      # nobody else may have the link up (no Cockpit open): ask the Cube now
    rec_t, pix_t = _mtime(CUBE_VERSION_RECORD), _mtime(PIX_VERSION_FILE)
    try:
        if rec_t is not None and (pix_t is None or rec_t >= pix_t):
            with open(CUBE_VERSION_RECORD, "r") as f:
                m = _VERSION_NUM.search(f.read())
            return ("ArduCopter %s" % m.group(1)) if m else ""
        if pix_t is not None:
            with open(PIX_VERSION_FILE, "r") as f:
                for line in f:
                    m = _VERSION_NUM.search(line)
                    if m and line.strip().lower() != "unknown":
                        return "ArduCopter %s" % m.group(1)
    except Exception:
        pass
    return ""


def is_vehicle_armed(wake=True, wait=2.5):
    """Return True if the vehicle is currently armed (thread-safe).
    wake=True (safety checks before flashing, calibration, Wi-Fi changes): if the link was
    idle, bring it up and wait briefly for a fresh heartbeat so the answer isn't stale.
    wake=False (background interlock): just report the last known state."""
    try:
        if 'telemetry' not in globals() or not telemetry:
            return False
        if wake:
            was_idle = telemetry.mavlink_idle
            note_demand()
            # only right after waking from idle (not when the Cube is simply offline)
            if was_idle and _started and time.time() - telemetry.last_vehicle_heartbeat > 3.0:
                deadline = time.time() + wait
                while time.time() < deadline and time.time() - telemetry.last_vehicle_heartbeat > 3.0:
                    time.sleep(0.1)
        with telemetry.lock:
            return bool(telemetry.armed)
    except Exception:
        pass
    return False


def handle_action(action, custom_mode=None):
    """
    Handle flight mode changes, disarming, Smart Shots (start_shot: custom_mode = shot id;
    follow_style: hold / leash / freelook; selfie_settings: {distance, rise, speed}) and the
    precision landing commands (camera_down, camera_paddle, prec_loiter: custom_mode = on/off) and,
    with a SIYI A8 Mini set up, its camera (gimbal_zoom: in/out/stop/wide, gimbal_photo,
    gimbal_record: on/off, gimbal_center, gimbal_resolution: 720/1080/1440/2160 with the test firmware) and,
    with a GoPro in the stock gimbal, gopro_photo, gopro_record: on/off, gopro_mode: video/photo and
    gopro_video: {res, fps, fov}.
    CRITICAL SAFETY: Arm command execution is strictly controlled and reserved for the user.
    """
    if action == "set_mode":
        mode_id = None
        if isinstance(custom_mode, int):
            mode_id = custom_mode
        elif custom_mode is not None:
            clean = str(custom_mode).strip().upper()
            mode_id = MODE_NAME_TO_ID.get(clean)
            if mode_id is None:
                try:
                    mode_id = int(clean)
                except ValueError:
                    pass
        if mode_id is not None:
            mav_client.send_set_mode_command(mode_id)
            try:
                from pymavlink import mavutil
                for ep in ['udpout:%s:%d' % SOLO_TELEM_INJECT]:
                    try:
                        m = mavutil.mavlink_connection(ep, source_system=254)
                        m.mav.set_mode_send(1, mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, mode_id)
                        m.close()
                    except Exception:
                        pass
            except Exception:
                pass
            mode_name = ARDUCOPTER_MODES.get(mode_id, str(mode_id))
            telemetry.add_message("Dispatched Mode Change: %s" % mode_name, 6)
            return {"status": "ok", "message": "Mode change dispatched to %s" % mode_name}
        return {"status": "error", "message": "Invalid flight mode: %s" % str(custom_mode)}
    
    elif action == "disarm":
        mav_client.send_arm_command(False)
        telemetry.add_message("Dispatched: DISARM MOTORS", 6)
        return {"status": "ok", "message": "Disarm command dispatched"}

    elif action == "arm":
        # ARMING ONLY PERMITTED ON DIRECT USER DISPATCH
        mav_client.send_arm_command(True)
        telemetry.add_message("Dispatched: ARM MOTORS", 4)
        return {"status": "ok", "message": "Arm command dispatched"}

    elif action == "start_shot":
        try:
            shot_id = int(custom_mode)
        except (TypeError, ValueError):
            return {"status": "error", "message": "Invalid Smart Shot: %s" % str(custom_mode)}
        ok, msg = smart_shots.start_shot(shot_id, app_ip=find_app_on_shotmanager(),
                                         armed=is_vehicle_armed(wake=True))
        if not ok:
            telemetry.add_message("Smart Shot: %s" % msg, 4)
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "end_shot":
        ok, msg = smart_shots.end_shot()
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "follow_style":
        ok, msg = smart_shots.set_follow_style(str(custom_mode).strip().lower())
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "selfie_settings":
        ok, msg = smart_shots.set_selfie(custom_mode)
        return {"status": "ok" if ok else "error", "message": msg}

    elif action in ("camera_down", "camera_paddle"):
        ok, msg = precland.set_camera(action == "camera_down")
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "gimbal_zoom":
        ok, msg = gimbal_camera.zoom(custom_mode)
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "gimbal_photo":
        ok, msg = gimbal_camera.photo()
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "gimbal_record":
        on = str(custom_mode).strip().lower()
        if on not in ("on", "off"):
            return {"status": "error", "message": "Record: say on or off."}
        ok, msg = gimbal_camera.record(on == "on")
        return {"status": "ok" if ok else "error", "message": msg, "recording": gimbal_camera.recording}

    elif action == "gimbal_resolution":
        ok, msg = gimbal_camera.set_resolution(custom_mode)
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "gimbal_center":
        ok, msg = gimbal_camera.center()
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "gopro_photo":
        ok, msg = gopro.photo()
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "gopro_record":
        on = str(custom_mode).strip().lower()
        if on not in ("on", "off"):
            return {"status": "error", "message": "Record: say on or off."}
        ok, msg = gopro.record(on == "on")
        return {"status": "ok" if ok else "error", "message": msg, "recording": gopro.recording}

    elif action == "gopro_mode":
        ok, msg = gopro.set_mode(custom_mode)
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "gopro_video":
        ok, msg = gopro.set_video(custom_mode)
        return {"status": "ok" if ok else "error", "message": msg}

    elif action == "prec_loiter":
        on = str(custom_mode).strip().lower()
        if on not in ("on", "off"):
            return {"status": "error", "message": "Precision Loiter: say on or off."}
        ok, msg = precland.set_precision_loiter(on == "on")
        return {"status": "ok" if ok else "error", "message": msg}

    return {"status": "error", "message": "Unknown action"}
