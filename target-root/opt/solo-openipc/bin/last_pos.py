#!/usr/bin/env python
# /opt/solo-openipc/bin/last_pos.py  (stock Python 2.7 only on the controller)
#
# The vehicle's last known GPS position, kept on the controller for finding a lost
# drone (Jon, 2026-12-15). Not a process of its own: the programs that already read
# the vehicle's MAVLink feed it every message they parse,
#   Solo-NG / OpenIPC camera mode   bin/rc_bridge.py (the WFB-NG telemetry downlink)
#   Solo (stock SoloLink) mode      bin/stock_menu.py (telem_ctrl's tlog copy)
# and the phone page (web/settings_server.py, /api/status) and the HDMI menu
# (bin/menu.py, "Last position") read the file back with read().
#
# The file (JSON, /log/solo-openipc/last-position.json) survives reboots and
# reinstalls. It is written atomically (temp file + rename), only while the GPS has a
# 2D/3D fix:
#   armed      every WRITE_ARMED_S, and at once on disarm (the landing or crash spot)
#   disarmed   every WRITE_IDLE_S while the vehicle is heard and has moved, so a drone
#              that came down and is still powered keeps reporting where it lies
#
#   python last_pos.py          print the stored position
#
# Messages used: HEARTBEAT (armed), GLOBAL_POSITION_INT (lat/lon/alt), GPS_RAW_INT
# (fix, satellites, GPS UTC time; lat/lon too if GLOBAL_POSITION_INT is missing).

import json
import math
import os
import struct
import sys
import threading
import time

PATH = "/log/solo-openipc/last-position.json"
WRITE_ARMED_S = 3.0
WRITE_IDLE_S = 60.0
IDLE_MOVE_M = 5.0           # disarmed: only rewrite after moving this far
GPI_FRESH_S = 3.0           # prefer GLOBAL_POSITION_INT while it is this fresh
FIX_NAMES = {0: "no GPS", 1: "no fix", 2: "2D fix", 3: "3D fix", 4: "DGPS", 5: "RTK float", 6: "RTK fixed"}


def dist_m(la1, lo1, la2, lo2):
    la1, lo1, la2, lo2 = map(math.radians, (la1, lo1, la2, lo2))
    x = (lo2 - lo1) * math.cos((la1 + la2) / 2)
    return math.hypot(x, la2 - la1) * 6371000.0


def clock_ok(t):
    """The controller clock is only right once a Solo's GPS has set it (or NTP)."""
    return t > 1600000000


class PositionLog(object):
    def __init__(self, tsys=1, path=PATH, log=None):
        self.tsys, self.path, self.log = tsys, path, log
        self.armed = None
        self.fix, self.sats, self.gps_utc = None, None, None
        self.pos = None             # (lat, lon, alt_msl, rel_alt, heading)
        self.gpi_t = 0.0
        self.written = None         # (lat, lon) last written
        self.write_t = 0.0
        self.dirty_disarm = False
        self.err_logged = False
        self._lock = threading.Lock()
        self._pending = None        # newest record not yet on flash
        self._busy = False

    def feed(self, sysid, msgid, p, now=None):
        """One parsed MAVLink message (v1 or v2 payload; v2's trimmed zeros are padded)."""
        if sysid != self.tsys:
            return
        now = now or time.time()
        try:
            if msgid == 0:                       # HEARTBEAT
                p = p.ljust(9, b"\0")
                if ord(p[4:5]) == 6:             # a GCS, not the vehicle
                    return
                armed = bool(ord(p[6:7]) & 0x80)
                if self.armed and not armed:
                    self.dirty_disarm = True
                self.armed = armed
            elif msgid == 33:                    # GLOBAL_POSITION_INT
                p = p.ljust(28, b"\0")
                lat, lon, alt, rel = struct.unpack_from("<iiii", p, 4)
                hdg = struct.unpack_from("<H", p, 26)[0]
                if lat or lon:
                    self.pos = (lat / 1e7, lon / 1e7, alt / 1000.0, rel / 1000.0,
                                None if hdg == 65535 else hdg / 100.0)
                    self.gpi_t = now
            elif msgid == 24:                    # GPS_RAW_INT
                p = p.ljust(30, b"\0")
                usec, lat, lon, alt = struct.unpack_from("<Qiii", p, 0)
                self.fix, self.sats = struct.unpack_from("<BB", p, 28)
                if self.sats == 255:
                    self.sats = None
                # ArduPilot sends UNIX time here once the GPS has it (else boot time)
                self.gps_utc = usec / 1e6 if usec > 1.6e15 else None
                if (lat or lon) and now - self.gpi_t > GPI_FRESH_S:
                    self.pos = (lat / 1e7, lon / 1e7, alt / 1000.0, None, None)
            else:
                return
        except (struct.error, TypeError):
            return
        self.maybe_write(now)

    def has_fix(self):
        return self.pos is not None and (self.fix is None or self.fix >= 2)

    def maybe_write(self, now):
        if not self.has_fix():
            return
        if self.dirty_disarm:
            self.dirty_disarm = False
        elif self.armed:
            if now - self.write_t < WRITE_ARMED_S:
                return
        else:
            if now - self.write_t < WRITE_IDLE_S:
                return
            if self.written is not None and \
                    dist_m(self.written[0], self.written[1], self.pos[0], self.pos[1]) < IDLE_MOVE_M:
                self.write_t = now      # still there: look again later
                return
        self.write(now)

    def write(self, now):
        lat, lon, alt, rel, hdg = self.pos
        rec = {"lat": round(lat, 7), "lon": round(lon, 7),
               "alt_msl": None if alt is None else round(alt, 1),
               "alt_rel": None if rel is None else round(rel, 1),
               "heading": hdg, "fix": self.fix, "sats": self.sats,
               "armed": bool(self.armed),
               # GPS time first: the controller clock can be wrong (no RTC, 1970)
               "time": self.gps_utc or (now if clock_ok(now) else None)}
        self.written = (lat, lon)
        self.write_t = now
        # The file goes out on a thread of its own: fsync on the controller's flash can
        # take a second or more while other data (the DVR recording) is being written,
        # and the callers are the stick loops (rc_bridge.py). Done inline, that wait
        # paused the sticks every few seconds in flight (2026-12-18 bench, up to 1.4 s).
        with self._lock:
            self._pending = rec
            if self._busy:
                return              # the running write picks up the newest record next
            self._busy = True
        t = threading.Thread(target=self._writer)
        t.daemon = True
        t.start()

    def _writer(self):
        while True:
            with self._lock:
                rec = self._pending
                self._pending = None
                if rec is None:
                    self._busy = False
                    return
            self._save(rec)

    def _save(self, rec):
        tmp = self.path + ".tmp"
        try:
            d = os.path.dirname(self.path)
            if not os.path.isdir(d):
                os.makedirs(d)
            f = open(tmp, "w")
            json.dump(rec, f)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.rename(tmp, self.path)
            self.err_logged = False
        except (IOError, OSError) as e:
            if not self.err_logged and self.log:
                self.log("last position: %s" % e)
            self.err_logged = True

    def wait(self, timeout=5.0):
        """Until the background write is done (tests, and before exiting)."""
        end = time.time() + timeout
        while time.time() < end:
            with self._lock:
                if not self._busy:
                    return True
            time.sleep(0.01)
        return False


def read(path=None):
    """The stored position as a dict (+ "maps" link, "fix_name"), or None."""
    try:
        rec = json.load(open(path or PATH))
        float(rec["lat"]), float(rec["lon"])
    except (IOError, OSError, ValueError, KeyError, TypeError):
        return None
    rec["maps"] = "https://maps.google.com/?q=%.7f,%.7f" % (rec["lat"], rec["lon"])
    rec["fix_name"] = FIX_NAMES.get(rec.get("fix"), "fix ?") if rec.get("fix") is not None else ""
    return rec


def age_text(t, now=None):
    """'12 min ago' etc., or '' when either clock is unknown."""
    now = now or time.time()
    if not t or not clock_ok(now):
        return ""
    s = now - t
    if s < -60:
        return ""
    if s < 90:
        return "just now"
    if s < 5400:
        return "%d min ago" % (s // 60)
    if s < 172800:
        return "%.1f h ago" % (s / 3600.0)
    return "%d days ago" % (s // 86400)


def time_text(t):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t)) if t else "unknown"


if __name__ == "__main__":
    r = read(sys.argv[1] if len(sys.argv) > 1 else None)
    if r is None:
        print("No position recorded yet")
    else:
        print("%.7f, %.7f  alt %s m (rel %s m)  %s, %s sats  %s %s\n%s" % (
            r["lat"], r["lon"], r.get("alt_msl"), r.get("alt_rel"), r["fix_name"], r.get("sats"),
            time_text(r.get("time")), age_text(r.get("time")), r["maps"]))
