#!/usr/bin/env python3
# test-cockpit-server.py   (Linux / WSL, Python 3 with pymavlink; run from the repo root)
# bin/cockpit_server.py against a made-up Solo and login (site_server.py's): its telemetry port with a Cube and a
# GoPro in the gimbal behind it, and its shot manager. The telemetry part is test-param-server.py's.
import base64
import http.client
import importlib.util
import json
import math
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("tps", os.path.join(HERE, "test-param-server.py"))
tps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tps)
mav1 = tps.mav1

PORT, WEB, TELEM, SHOT, FOLLOW, OSD = 18093, 18010, 14999, 15507, 15558, 15591
SERVER = "target-root/opt/solo-openipc/bin/cockpit_server.py"
HOME = (47.0, 8.0)
FOLLOW_OPTIONS = 119      # SOLO_FOLLOW_OPTIONS_V2


class Cube(tps.Cube):
    """Also flies, answers commands and has a GoPro in the gimbal. got: what it was told."""

    def reset(self):
        super().reset()
        self.got, self.armed, self.mode, self.alt, self.result = [], False, 5, 0.0, 0
        self.params.update(PLND_ENABLED=1.0, PLND_TYPE=1.0, PLND_LAG=0.25, MNT1_TYPE=8.0, CAM1_TYPE=4.0)
        self.gopro, self.rec, self.gmode, self.video = False, 0, 0, [3, 4, 0, 0]
        self.gim = mav1.MAVLink(None, 1, 154)
        self.next = 0

    def gimbal_says(self, m):
        for a in list(self.clients):
            self.s.sendto(m.pack(self.gim), a)

    def run(self):
        # the parameter part handles what it knows; everything is looked at here first
        real, me = self.s, self

        class Tap(object):
            def __getattr__(self, n):
                return getattr(real, n)

            def recvfrom(self, n):
                me.flying()
                d, a = real.recvfrom(n)
                if len(d) >= 8 and d[0] == 254 and len(d) == d[1] + 8 and me.alive:
                    me.clients[a] = time.time()
                    me.on_message(me.rx.decode(bytearray(d)))
                return d, a
        self.rx = mav1.MAVLink(None, 1, 1)
        self.s = Tap()
        super().run()

    def vehicle(self):
        pass                        # flying() does it

    def flying(self):
        now = time.time()
        if now < self.next or not self.alive:
            return
        self.next = now + 0.1
        lat, lon = int(HOME[0] * 1e7), int(HOME[1] * 1e7)
        self.send(mav1.MAVLink_heartbeat_message(2, 3, 128 if self.armed else 0, self.mode, 4, 3))
        self.send(mav1.MAVLink_attitude_message(1, 0.1, -0.2, 1.0, 0, 0, 0))
        self.send(mav1.MAVLink_global_position_int_message(1, lat, lon, 500000, int(self.alt * 1000), 100, 0, -50, 9000))
        self.send(mav1.MAVLink_gps_raw_int_message(1, 3, lat, lon, 500000, 80, 120, 0, 0, 14))
        self.send(mav1.MAVLink_sys_status_message(0, 0, 0, 100, 15800, 1250, 77, 0, 0, 0, 0, 0, 0))
        self.send(mav1.MAVLink_vfr_hud_message(1.5, 2.5, 90, 33, 500, 0.5))
        if self.gopro:
            self.gimbal_says(mav1.MAVLink_gopro_heartbeat_message(2, self.gmode, self.rec))

    def on_message(self, m):
        kind = m.get_type()
        if kind == "SET_MODE":
            self.mode = m.custom_mode
            self.got.append(("mode", m.custom_mode))
        elif kind == "COMMAND_LONG":
            if m.command == 520:
                self.send(mav1.MAVLink_autopilot_version_message(0, 4 << 24 | 6 << 16 | 2 << 8 | 255, 0, 0, 0, [0] * 8, [0] * 8, [0] * 8, 0, 0, 0))
                return
            if m.command == 400:
                self.armed = m.param1 == 1
            self.got.append((m.command,) + tuple(getattr(m, "param%d" % i) for i in range(1, 8)))
            self.send(mav1.MAVLink_command_ack_message(m.command, self.result))
        elif kind == "LANDING_TARGET":
            self.got.append(("pad", round(m.angle_x, 2), round(m.angle_y, 2), round(m.distance, 1), m.frame))
        elif kind == "GPS_RTCM_DATA":
            self.got.append(("rtcm", m.flags & 1, bytes(m.data)[:m.len]))
        elif kind == "GOPRO_GET_REQUEST" and self.gopro:
            v = {3: [88, 0, 0, 0], 4: [4, 0, 0, 0], 5: self.video}.get(m.cmd_id)
            self.gimbal_says(mav1.MAVLink_gopro_get_response_message(m.cmd_id, 0 if v else 1, v or [0] * 4))
        elif kind == "GOPRO_SET_REQUEST" and self.gopro:
            v = list(m.value)
            self.got.append(("gopro", m.cmd_id, v))
            if m.cmd_id == 1:
                self.gmode = v[0]
            elif m.cmd_id == 2 and self.gmode == 0:
                self.rec = v[0]
            elif m.cmd_id == 5:
                self.video = v
            self.gimbal_says(mav1.MAVLink_gopro_set_response_message(m.cmd_id, 0))


class Shots(threading.Thread):
    """The Solo's shot manager, the app's side (appManager.py): one app, by its address."""

    def __init__(self, port=SHOT, follow=FOLLOW, ip="127.0.0.1"):
        super().__init__(daemon=True)
        self.l = socket.create_server((ip, port))
        self.u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.u.bind((ip, follow))
        self.u.settimeout(0.1)
        self.reset()
        threading.Thread(target=self.positions, daemon=True).start()

    def reset(self):
        self.got, self.fixes, self.refuse, self.busy, self.app, self.closed = [], [], None, False, None, 0

    def positions(self):
        while True:
            try:
                d = self.u.recv(100)
                self.fixes.append((time.time(), struct.unpack("<IIddf", d)))
            except socket.timeout:
                pass

    def say(self, kind, value):
        self.app.sendall(struct.pack("<II", kind, len(value)) + value)

    def run(self):
        while True:
            c, _ = self.l.accept()
            if self.busy:
                c.close()
                continue
            self.app, buf = c, b""
            self.say(0, struct.pack("<i", -1))
            while True:
                try:
                    d = c.recv(1024)
                except OSError:
                    d = b""
                if not d:
                    break
                buf += d
                while len(buf) >= 8 and len(buf) >= 8 + struct.unpack("<I", buf[4:8])[0]:
                    kind, n = struct.unpack("<II", buf[:8])
                    v, buf = buf[8:8 + n], buf[8 + n:]
                    self.got.append((kind, v))
                    if kind == 1:
                        shot = struct.unpack("<i", v)[0]
                        if self.refuse is not None and shot >= 0:
                            self.say(21, struct.pack("<I", self.refuse))
                        else:
                            self.say(0, v)
            self.closed += 1
            c.close()


class Web(BaseHTTPRequestHandler):
    token, busy, checks, slow = "secret1", None, 0, 0

    def log_message(self, *a):
        pass

    def do_GET(self):
        ok = self.headers.get("X-Auth-Token") == Web.token
        time.sleep(Web.slow)
        code, body = 200, {}
        if self.path == "/api/auth/check":
            Web.checks += 1
            body = {"authenticated": ok}
        elif self.path == "/api/busy":
            body = {"busy": Web.busy}
        else:
            code = 404
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def ask(path, body=None, headers=None, timeout=30):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
                  {"X-Auth-Token": Web.token} if headers is None else headers)
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


def act(action, mode=None):
    s, r = ask("/api/action", {"action": action, "mode": mode})
    return r["status"], r["message"]


def telem(**h):
    return ask("/api/telemetry?msgs_since=none")[1]


def until(fn, secs=6):
    end = time.time() + secs
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def rtcm(body):
    frame = b"\xd3" + struct.pack(">H", len(body)) + body
    crc = 0
    for x in frame:
        crc ^= x << 16
        for _ in range(8):
            crc = crc << 1 ^ (0x1864cfb if crc & 0x800000 else 0)
    return frame + struct.pack(">I", crc)[1:]


class Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cube, cls.shots = Cube(), Shots()
        cls.cube.start()
        cls.shots.start()
        cls.data = tempfile.TemporaryDirectory()
        cls.osd = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cls.osd.bind(("127.0.0.1", OSD))
        cls.osd.settimeout(3)
        cls.log = open(cls.data.name + "/log", "a")
        e = dict(os.environ, COCKPIT_PORT=str(PORT), SWU_SOLO="127.0.0.1:%d" % WEB, SWU_SITE="127.0.0.1:%d" % WEB, COCKPIT_COPTER="127.0.0.1",
                 COCKPIT_TELEM_PORT=str(TELEM), COCKPIT_SHOT_PORT=str(SHOT), COCKPIT_FOLLOW_PORT=str(FOLLOW),
                 COCKPIT_OSD_PORT=str(OSD), COCKPIT_DATA=cls.data.name + "/d", PYTHONDONTWRITEBYTECODE="1")
        cls.p = subprocess.Popen([sys.executable, SERVER], env=e, stdout=cls.log, stderr=cls.log)
        def up():
            with socket.socket() as s:
                return s.connect_ex(("127.0.0.1", PORT)) == 0
        if not until(up, 10):
            raise SystemExit("cockpit_server does not start")

    @classmethod
    def tearDownClass(cls):
        cls.p.terminate()
        cls.p.wait()
        cls.data.cleanup()

    def setUp(self):
        self.cube.reset()
        self.shots.reset()
        Web.busy = None
        Web.slow, Web.token = 0, "secret1"
        self.web = None
        self.web_on()
        # what the last test left behind is gone
        self.assertTrue(until(lambda: telem()["connected"] and not telem()["armed"]), "no telemetry")
        if telem()["gopro"]["present"]:
            self.assertTrue(until(lambda: not telem()["gopro"]["present"]))
            time.sleep(1.5)

    def web_on(self):
        self.web = ThreadingHTTPServer(("127.0.0.1", WEB), Web)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    def web_off(self):
        if self.web:
            self.web.shutdown()
            self.web.server_close()
            self.web = None

    def tearDown(self):
        if telem()["smart_shot"]["shot"] >= 0:
            act("end_shot")
            self.assertTrue(until(lambda: telem()["smart_shot"]["shot"] == -1))
        self.web_off()
        self.assertIsNone(self.p.poll(), "cockpit_server died")
        self.assertEqual(self.cube.bad, 0, "packets the stock telem_forwarder would throw away")
        with open(self.log.name) as f:
            self.assertNotIn("Traceback", f.read())

    def fly(self, alt=10.0):
        self.cube.armed, self.cube.alt = True, alt
        self.assertTrue(until(lambda: telem()["armed"] and telem()["alt_rel"] == alt))

    # ------------------------------------------------------------ live data
    def test_values(self):
        self.fly(12.5)
        t = telem()
        self.assertEqual((t["flight_mode"], t["voltage"], t["battery_remaining"], t["satellites"], t["hdop"]),
                         ("LOITER", 15.8, 77, 14, 0.8))
        self.assertEqual((t["roll"], t["pitch"], t["alt_rel"], t["groundspeed"]), (5.73, -11.46, 12.5, 2.5))

    def test_gps_for_the_compass_card(self):
        self.assertTrue(until(lambda: ask("/api/calib/gps")[1]["fresh"]))
        g = ask("/api/calib/gps")[1]
        self.assertEqual((g["quality"], g["satellites"], g["hdop"], g["fix_type"]), ("good", 14, 0.8, 3))
        self.cube.alive = False
        self.assertTrue(until(lambda: not ask("/api/calib/gps")[1]["fresh"], 8))
        self.assertEqual(ask("/api/calib/gps")[1]["quality"], "none")

    def test_message_log_only_when_it_changed(self):
        seq = ask("/api/telemetry?msgs_since=-1")[1]
        self.assertTrue(seq["mavlink_messages"])
        self.assertIsNone(ask("/api/telemetry?msgs_since=%d" % seq["messages_seq"])[1]["mavlink_messages"])
        self.assertTrue(ask("/api/telemetry?msgs_since=x")[1]["mavlink_messages"])
        self.assertEqual(len([k for k in ask("/api/telemetry")[1] if k in ("messages", "mavlink_messages")]), 2)

    def test_link_only_while_a_page_is_open(self):
        self.assertTrue(until(lambda: self.cube.clients))
        time.sleep(22)              # 10 s without a page, then 10 s until the Solo forgets this client
        self.assertFalse(self.cube.clients)
        self.assertTrue(until(lambda: telem()["connected"]))

    def test_cube_silent(self):
        self.cube.alive = False
        self.assertTrue(until(lambda: not telem()["connected"], 8))

    def test_hdmi_overlay_gets_the_camera(self):
        self.cube.gopro = True
        until(lambda: telem()["gopro"].get("video"))
        act("gopro_record", "on")
        self.osd.settimeout(3)
        seen = []
        for _ in range(60):
            seen.append(self.osd.recv(200).decode())
            if seen[-1].startswith("rec=1"):
                break
        self.assertIn("rec=1;res=1080;rect=", seen[-1])
        self.assertFalse([s for s in seen if "cpu=" in s])
        act("gopro_record", "off")

    # ------------------------------------------------------------- buttons
    def test_flight_mode_is_sent_twice(self):
        t = time.time()
        self.assertEqual(act("set_mode", "RTL"), ("ok", "Mode change dispatched to RTL"))
        self.assertLess(time.time() - t, 0.5)
        self.assertEqual(self.cube.got, [("mode", 6)] * 2)
        self.assertTrue(until(lambda: telem()["flight_mode"] == "RTL"))
        self.assertEqual(act("set_mode", 9)[0], "ok")
        self.assertEqual(act("set_mode", "nonsense")[0], "error")
        self.assertEqual(act("fly_away")[0], "error")
        self.assertEqual([g[1] for g in self.cube.got], [6, 6, 9, 9])

    def test_arm_once_disarm_twice(self):
        act("arm")
        self.assertTrue(until(lambda: telem()["armed"]))
        self.assertEqual([g[:2] for g in self.cube.got], [(400, 1)])
        act("disarm")
        self.assertTrue(until(lambda: not telem()["armed"]))
        self.assertEqual([g[:2] for g in self.cube.got], [(400, 1), (400, 0), (400, 0)])

    def test_gopro(self):
        self.assertEqual(act("gopro_photo")[0], "error")
        self.cube.gopro = True
        self.assertTrue(until(lambda: (telem()["gopro"].get("video") or {}).get("res") == 3))
        g = telem()["gopro"]
        self.assertEqual((g["connected"], g["battery"], g["model_name"]), (True, 88, "HERO4 Black"))
        self.assertEqual(act("gopro_record", "on"), ("ok", "Recording."))
        self.assertTrue(telem()["gopro"]["recording"])
        self.assertEqual(act("gopro_mode", "photo"), ("error", "Stop recording first."))
        self.assertEqual(act("gopro_record", "off"), ("ok", "Recording stopped."))
        self.assertEqual(act("gopro_photo"), ("ok", "Photo taken."))
        self.assertEqual(act("gopro_mode", "video")[0], "ok")
        self.assertEqual(act("gopro_video", {"res": 1, "fps": 60, "fov": 1})[0], "ok")
        self.assertEqual(self.cube.video[:3], [1, 7, 1])

    def test_siyi(self):
        self.assertTrue(ask("/api/camera/check")[1]["siyi"])
        for a, m, want in (("gimbal_zoom", "in", (531, 1, 1)), ("gimbal_zoom", "out", (531, 1, -1)),
                           ("gimbal_zoom", "stop", (531, 1, 0)), ("gimbal_zoom", "wide", (531, 2, 0)),
                           ("gimbal_photo", None, (2000, 0, 0)), ("gimbal_record", "on", (2500, 0, 0)),
                           ("gimbal_record", "off", (2501, 0, 0)), ("gimbal_center", None, (205, 0, 0)),
                           ("gimbal_resolution", 1080, (218, 188, 0))):
            self.cube.got = []
            self.assertEqual(act(a, m)[0], "ok", a)
            self.assertTrue(until(lambda: self.cube.got, 1), a)
            self.assertEqual([g[:3] for g in self.cube.got], [want], a)     # once: a second photo would be a second picture
        self.cube.result = 4
        self.assertEqual(act("gimbal_zoom", "in")[0], "error")

    def test_camera_check_while_the_gimbal_is_updated(self):
        Web.busy = "A gimbal firmware update is running"
        self.assertFalse(ask("/api/camera/check")[1]["ready"])
        self.assertIn("update is running", ask("/api/precland/check")[1]["message"])

    # --------------------------------------------------- precision landing, RTK
    def test_precision_landing(self):
        self.assertTrue(ask("/api/precland/check")[1]["ready"])
        s, r = ask("/api/precland/target", {"angle_x": 0.1, "angle_y": -0.1, "distance": 5, "size_x": 0.05, "size_y": 0.05, "age_ms": 50})
        self.assertTrue(r["ok"], r)
        self.assertTrue(until(lambda: self.cube.got, 1))
        self.assertEqual((self.cube.got[0][0], self.cube.got[0][4]), ("pad", 20))
        self.assertTrue(telem()["precland"])
        for a, m, cmd in (("camera_down", None, 205), ("camera_paddle", None, 205), ("prec_loiter", "on", 218)):
            self.cube.got = []
            self.assertEqual(act(a, m)[0], "ok")
            self.assertTrue(until(lambda: any(g[0] == cmd for g in self.cube.got), 1), a)
        self.assertTrue(ask("/api/precland/note", {"text": "hello", "show": True})[1]["ok"])
        self.assertIn("hello", json.dumps(ask("/api/telemetry?msgs_since=-1")[1]["mavlink_messages"]))

    def test_rtk(self):
        frames = [rtcm(struct.pack(">H", 1077 << 4) + bytes(range(60))), rtcm(struct.pack(">H", 1005 << 4) + os.urandom(400))]
        s, r = ask("/api/rtk/rtcm", {"frames": [base64.b64encode(f).decode() for f in frames]})
        self.assertTrue(r["ok"], r)
        self.assertTrue(until(lambda: len(self.cube.got) >= 4, 2), self.cube.got)
        self.assertEqual(b"".join(g[2] for g in self.cube.got), b"".join(frames))

    # -------------------------------------------------------------- Smart Shots
    def fix(self, lat=HOME[0], lon=HOME[1], acc=4.0):
        return ask("/api/follow/location", {"lat": lat, "lon": lon, "alt": 500, "accuracy": acc, "speed": 0,
                                            "bearing": 0, "age_ms": 0})[1]

    def test_shot_needs_to_fly(self):
        self.assertEqual(act("start_shot", 1), ("error", "Smart Shots start only while the Solo is armed and flying."))
        self.assertEqual(self.shots.got, [])

    def test_orbit(self):
        self.fly()
        self.assertEqual(act("start_shot", 1)[0], "ok")
        self.assertEqual(telem()["smart_shot"]["shot"], 1)
        self.assertEqual(self.shots.got, [(1, struct.pack("<i", 1))])
        self.assertEqual(act("start_shot", 2)[0], "error")
        self.shots.say(0, struct.pack("<i", -1))        # the pilot presses Fly
        self.assertTrue(until(lambda: telem()["smart_shot"]["shot"] == -1 and self.shots.closed))

    def test_shot_refused(self):
        self.fly()
        self.shots.refuse = 2
        self.assertIn("did not start", act("start_shot", 1)[1])
        self.shots.refuse, self.shots.busy = None, True
        self.assertIn("busy with another app", act("start_shot", 1)[1])

    def test_selfie(self):
        self.fly()
        self.assertEqual(act("selfie_settings", {"distance": 40, "rise": 20, "speed": 4})[0], "ok")
        self.assertEqual(act("start_shot", 0)[0], "ok")
        self.assertTrue(until(lambda: len(self.shots.got) == 5, 2), self.shots.got)
        self.assertEqual([k for k, _ in self.shots.got], [1, 2, 2, 2, 20])
        a, b = (struct.unpack("<ddf", self.shots.got[i][1]) for i in (1, 2))
        dist = math.hypot((b[0] - a[0]) * 111320, (b[1] - a[1]) * 111320 * math.cos(math.radians(a[0])))
        self.assertAlmostEqual(dist, 40, delta=0.5)
        self.assertEqual((a[2], b[2]), (10, 30))

    def test_follow(self):
        self.fly()
        self.assertIn("Follow cannot start", act("start_shot", 5)[1])
        stop = threading.Event()

        def phone():
            while not stop.is_set():
                self.fix()
                time.sleep(0.5)
        t = threading.Thread(target=phone)
        t.start()
        try:
            time.sleep(0.7)
            self.assertEqual(act("start_shot", 5)[0], "ok")
            time.sleep(3)
            n = [f for f in self.shots.fixes if f[0] > time.time() - 2]
            self.assertTrue(44 <= len(n) <= 54, "%d positions in 2 s" % len(n))
            self.assertAlmostEqual(n[-1][1][2], HOME[0], places=6)
            self.assertEqual(self.shots.got[1], (FOLLOW_OPTIONS, struct.pack("<fii", 0, 0, 0)))
            self.assertEqual(act("follow_style", "leash")[0], "ok")
            self.assertTrue(until(lambda: self.shots.got[-1] == (FOLLOW_OPTIONS, struct.pack("<fii", 0, 0, 2)), 1))
        finally:
            stop.set()
            t.join()
        # the phone is gone: the shot is ended
        self.assertTrue(until(lambda: telem()["smart_shot"]["shot"] == -1, 6))
        self.assertEqual(self.shots.got[-1], (1, struct.pack("<i", -1)))

    # ------------------------------------------------------- login, other jobs
    def test_login(self):
        for h in ({}, {"X-Auth-Token": "wrong"}, {"Cookie": "solo_session=secret1"}):
            self.assertEqual(ask("/api/action", {"action": "arm"}, headers=h)[0], 401)
        for h in ({}, {"X-Auth-Token": "wrong"}):
            self.assertEqual(ask("/api/telemetry", headers=h)[0], 401)
        self.assertEqual(ask("/api/telemetry", headers={"Cookie": "solo_session=secret1"})[0], 200)
        self.assertEqual(self.cube.got, [])

    def test_solo_is_not_asked_for_every_request(self):
        n = Web.checks
        for _ in range(50):
            telem()
        self.assertLessEqual(Web.checks - n, 1)

    def test_login_taken_back(self):
        telem()
        old, Web.token = Web.token, "new"
        self.assertTrue(until(lambda: ask("/api/telemetry", headers={"X-Auth-Token": old})[0] == 401, 33))
        self.assertEqual(ask("/api/action", {"action": "arm"}, headers={"X-Auth-Token": old})[0], 401)

    def test_buttons_work_while_the_solos_web_server_is_away_or_slow(self):
        telem()
        Web.slow = 3
        t = time.time()
        self.assertEqual(act("set_mode", "LOITER")[0], "ok")
        self.assertLess(time.time() - t, 0.5)
        self.web_off()
        self.assertEqual(act("set_mode", "RTL")[0], "ok")
        self.assertEqual(ask("/api/telemetry", headers={"X-Auth-Token": "other"})[0], 503)

    def test_link_closes_while_the_solo_updates_the_cube(self):
        Web.busy = "Firmware flashing is in progress"
        self.assertTrue(until(lambda: not telem()["connected"], 10))
        self.cube.clients = {}
        time.sleep(2)
        self.assertFalse(self.cube.clients)
        Web.busy = None
        self.assertTrue(until(lambda: telem()["connected"], 8))

    def test_unknown(self):
        self.assertEqual(ask("/api/other")[0], 404)
        self.assertEqual(ask("/api/other", {})[0], 404)


if __name__ == "__main__":
    ok = True
    if "CUBE_MAVLINK2" not in os.environ:       # first with the MAVLink 2 of Open Solo 4.1.0, then with MAVLink 1
        print("with MAVLink 2, then MAVLink 1", file=sys.stderr, flush=True)
        ok = subprocess.call([sys.executable] + sys.argv, env=dict(os.environ, CUBE_MAVLINK2="1")) == 0
    sys.exit(not (unittest.main(exit=False).result.wasSuccessful() and ok))
