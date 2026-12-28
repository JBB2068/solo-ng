#!/usr/bin/env python3
# test-param-server.py   (Linux / WSL, Python 3 with pymavlink; run from the repo root)
# bin/param_server.py against a made-up Solo and login (site_server.py's): its telemetry port. The telemetry
# part follows the stock telem_forwarder: every address that sends becomes a client for 10 s, and
# only MAVLink 1, one message per packet, gets through to the "Cube".
import http.client
import json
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

# MAVLink 1, as the stock library on Open Solo 4.0.0. CUBE_MAVLINK2=1: as Open Solo 4.1.0, where the controller's
# pymavlink talks MAVLink 2, the Solo's telem_forwarder passes it, and the Cube has MAVLink 2 on every port.
V2 = os.environ.get("CUBE_MAVLINK2") == "1"
if V2:
    os.environ["MAVLINK20"] = "1"
    from pymavlink.dialects.v20 import ardupilotmega as mav1
else:
    os.environ.pop("MAVLINK20", None)
    from pymavlink.dialects.v10 import ardupilotmega as mav1

PORT, WEB, CUBE = 18092, 18010, 14999
SERVER = "target-root/opt/solo-openipc/bin/param_server.py"


def table(version):
    p = {"SIM_%04d" % i: float(i) for i in range(900)}
    p.update({"RC%d_OPTION" % n: 0.0 for n in range(5, 17)})
    p.update({"MAV_SYSID": 1.0, "SERIAL1_PROTOCOL": 2.0 if V2 else 1.0, "SERIAL4_PROTOCOL": 2.0 if V2 else 1.0, "SERIAL1_BAUD": 921.0, "RTL_ALT": 4500.0, "BATT_LOW_VOLT": 14.0,
              "BATT_MONITOR": 5.0, "BATT_ARM_VOLT": 13.5, "BATT_CRT_VOLT": 13.5, "BATT_LOW_MAH": 520.0,
              "BATT_CRT_MAH": 250.0, "BATT_LOW_TIMER": 10.0, "BATT_FS_LOW_ACT": 1.0, "BATT_FS_CRT_ACT": 1.0,
              "BATT_FS_VOLTSRC": 0.0, "MOT_BAT_VOLT_MIN": 1.0, "MOT_BAT_VOLT_MAX": 1.0, "MOT_BAT_CURR_MAX": 1.0})
    p["WPNAV_SPEED" if version == "4.6" else "WP_SPD"] = 500.0 if version == "4.6" else 5.0
    return p


def pck(params):
    """ArduPilot's @PARAM/param.pck, all floats."""
    out, last = b"", ""
    for n in sorted(params):
        common = 0
        while common < min(len(last), len(n) - 1, 15) and last[common] == n[common]:
            common += 1
        rest = n[common:]
        out += bytes([4, common | (len(rest) - 1) << 4]) + rest.encode() + struct.pack("<f", params[n])
        last = n
    return struct.pack("<HHH", 0x671b, len(params), len(params)) + out


class Cube(threading.Thread):
    """telem_forwarder + ArduPilot."""

    def __init__(self):
        super().__init__(daemon=True)
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", CUBE))
        self.s.settimeout(0.02)
        self.reset()

    def reset(self):
        self.params, self.clients, self.bad, self.sets = table("4.7"), {}, 0, []
        self.alive, self.ftp, self.loss, self.refuse = True, True, 0, set()
        self.file, self.n = b"", 0
        self.commands = []

    def send(self, m, to=None):
        buf = m.pack(self.mav)
        self.n += 1
        if self.loss and self.n % self.loss == 0:
            return
        for a in [to] if to else list(self.clients):
            self.s.sendto(buf, a)

    def value(self, name):
        names = sorted(self.params)
        self.send(mav1.MAVLink_param_value_message(name.encode(), self.params[name], 9, len(names), names.index(name)))

    def vehicle(self):
        self.send(mav1.MAVLink_heartbeat_message(2, 3, 0, 0, 3, 3))
        self.send(mav1.MAVLink_attitude_message(1, 0, 0, 0, 0, 0, 0))

    def run(self):
        self.mav = mav1.MAVLink(None, 1, 1)
        rx = mav1.MAVLink(None, 1, 1)
        beat = 0
        while True:
            now = time.time()
            self.clients = {a: t for a, t in self.clients.items() if now - t < 10}
            if now - beat > 0.3 and self.alive:
                beat = now
                # the gimbal and the controller are on the link too
                gim = mav1.MAVLink(None, 1, 154)
                for a in list(self.clients):
                    self.s.sendto(mav1.MAVLink_heartbeat_message(26, 8, 0, 0, 0, 3).pack(gim), a)
                self.vehicle()
            try:
                d, a = self.s.recvfrom(4096)
            except socket.timeout:
                continue
            self.clients[a] = now
            one = len(d) >= 8 and ((d[0] == 254 and len(d) == d[1] + 8) or
                                   (V2 and d[0] == 253 and len(d) == d[1] + 12 + (13 if d[2] & 1 else 0)))
            if not one:
                self.bad += 1
                continue
            if not self.alive:
                continue
            m = rx.decode(bytearray(d))
            kind = m.get_type()
            if kind == "PARAM_REQUEST_LIST":
                for n in sorted(self.params):
                    self.value(n)
                    time.sleep(0.0005)
            elif kind == "PARAM_REQUEST_READ":
                n = m.param_id.rstrip("\0") if m.param_index < 0 else sorted(self.params)[m.param_index]
                if n in self.params:
                    self.value(n)
            elif kind == "PARAM_SET":
                n = m.param_id.rstrip("\0")
                if n in self.params:
                    if n not in self.refuse:
                        self.params[n] = m.param_value
                        self.sets.append(n)
                    self.value(n)
            elif kind == "COMMAND_LONG":
                self.commands.append(m.command)
                if not hasattr(self, "result"):          # test-cockpit-server.py's answers itself
                    self.send(mav1.MAVLink_command_ack_message(m.command, 0))
            elif kind == "FILE_TRANSFER_PROTOCOL" and self.ftp:
                self.on_ftp(bytes(bytearray(m.payload)), m.get_srcSystem())

    def on_ftp(self, p, sysid):
        seq, sess, op, size, _r, _b, _p, off = struct.unpack("<HBBBBBBI", p[:12])
        data, code = b"", 128
        if op == 4:
            self.file = pck(self.params)
            data = struct.pack("<I", len(self.file))
        elif op == 5:
            data = self.file[off:off + size]
            if not data:
                code, data = 129, b"\x06"
        raw = struct.pack("<HBBBBBBI", (seq + 1) & 0xffff, 0, code, len(data), op, 0, 0, off) + data
        self.send(mav1.MAVLink_file_transfer_protocol_message(0, sysid, 0, list(raw) + [0] * (251 - len(raw))))


class Web(BaseHTTPRequestHandler):
    token, busy, checks, no_tools = "secret1", None, 0, False     # both: the login and the Solo

    def log_message(self, *a):
        pass

    def do_GET(self):
        ok = self.headers.get("X-Auth-Token") == Web.token
        code, body = 200, {}
        if self.path == "/api/auth/check":
            Web.checks += 1
            body = {"authenticated": ok, "default_password": None}
        elif self.path == "/api/busy":
            code, body = (404, {"error": True}) if Web.no_tools else (200, {"busy": Web.busy})
        elif not ok:
            code, body = 401, {"error": True}
        elif self.path == "/api/params/export":
            body = "# 3DR Solo Parameter Export\n" + "\n".join("FROM_SOLO_%d %d" % (i, i) for i in range(50))
        b = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def ask(path, body=None, headers=None, timeout=60):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
                  {"X-Auth-Token": "secret1"} if headers is None else headers)
        r = c.getresponse()
        d = r.read()
        return r.status, json.loads(d) if "json" in r.getheader("Content-Type") else d.decode()
    finally:
        c.close()


class Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cube = Cube()
        cls.cube.start()
        cls.data = tempfile.TemporaryDirectory()
        cls.start()

    @classmethod
    def start(cls):
        e = dict(os.environ, PARAM_PORT=str(PORT), SWU_SOLO="127.0.0.1:%d" % WEB, SWU_SITE="127.0.0.1:%d" % WEB,
                 PARAM_CUBE="udpout:127.0.0.1:%d" % CUBE, PARAM_DATA=cls.data.name + "/params", PYTHONDONTWRITEBYTECODE="1")
        e["PARAM_OS_VERSION"] = cls.data.name + "/VERSION"
        cls.p = subprocess.Popen([sys.executable, SERVER], env=e, stdout=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", PORT), 1).close()
                return
            except OSError:
                time.sleep(0.1)
        raise SystemExit("param_server does not start")

    @classmethod
    def stop(cls):
        cls.p.terminate()
        cls.p.wait()

    @classmethod
    def tearDownClass(cls):
        cls.stop()
        cls.data.cleanup()

    def setUp(self):
        self.cube.reset()
        if V2:      # the controller runs Open Solo 4.1.0
            with open(self.data.name + "/VERSION", "w") as f:
                f.write("4.1.0\n3dr-controller\n")
        Web.busy, Web.no_tools = None, False
        self.web = None
        if "solo_away" not in self._testMethodName:
            self.web = ThreadingHTTPServer(("127.0.0.1", WEB), Web)
            threading.Thread(target=self.web.serve_forever, daemon=True).start()

    def tearDown(self):
        if self.web:
            self.web.shutdown()
            self.web.server_close()
        self.assertIsNone(self.p.poll(), "param_server died")
        self.assertEqual(self.cube.bad, 0, "packets the stock telem_forwarder would throw away")

    def test_00_pymavlink_only_when_needed(self):
        code = ("import sys; sys.path.insert(0, %r); import param_server as p; assert p.lazy_pymavlink(); "
                "from pymavlink import mavutil; assert 'pymavlink.mavutil' not in sys.modules; "
                "assert mavutil.mavlink.MAV_TYPE_GCS == 6; assert 'pymavlink.mavutil' in sys.modules" % os.path.dirname(SERVER))
        subprocess.check_call([sys.executable, "-B", "-c", code])

    def test_01_first_list_comes_from_the_solo(self):
        s, r = ask("/api/params")
        self.assertEqual((s, r["total"], r["count"]), (200, 50, 50))
        self.assertEqual(r["params"][0]["name"], "FROM_SOLO_0")

    def test_02_fetch(self):
        s, r = ask("/api/params/fetch-live", {})
        self.assertEqual(s, 200, r)
        self.assertIn("MAVFTP", r["message"])
        self.assertIn(str(len(self.cube.params)), r["message"])
        s, r = ask("/api/params?q=RTL_ALT")
        self.assertEqual([(p["name"], p["value"]) for p in r["params"]], [("RTL_ALT", 4500)])
        self.assertEqual(ask("/api/params/fetch-status")[1]["phase"], "done")

    def test_03_list_survives_a_restart(self):
        self.stop()
        self.start()
        self.assertEqual(ask("/api/params?q=RTL_ALT")[1]["params"][0]["value"], 4500)

    def test_fetch_without_mavftp_and_with_losses(self):
        self.cube.ftp, self.cube.loss = False, 23
        s, r = ask("/api/params/fetch-live", {}, timeout=200)
        self.assertEqual(s, 200, r)
        self.assertIn("PARAM_REQUEST_LIST", r["message"])

    def test_save(self):
        s, r = ask("/api/params/save", {"params": {"RTL_ALT": "3000", "BATT_LOW_VOLT": 14.25}})
        self.assertEqual(s, 200, r)
        self.assertEqual((self.cube.params["RTL_ALT"], self.cube.params["BATT_LOW_VOLT"]), (3000, 14.25))
        self.assertIn("RTL_ALT 3000", ask("/api/params/export")[1])

    def test_save_refused_by_the_cube(self):
        self.cube.refuse = {"RTL_ALT"}
        s, r = ask("/api/params/save", {"params": {"RTL_ALT": 1234}})
        self.assertEqual(s, 400)
        self.assertIn("rejected", r["message"])

    def test_save_unknown_name(self):
        s, r = ask("/api/params/save", {"params": {"NO_SUCH": 1}})
        self.assertEqual((s, self.cube.sets), (400, []))
        self.assertIn("does not exist", r["message"])

    def test_save_old_copter_gets_the_old_name(self):
        self.cube.params = table("4.6")
        s, r = ask("/api/params/save", {"params": {"WP_SPD": 12}})
        self.assertEqual((s, self.cube.params["WPNAV_SPEED"]), (200, 1200), r)

    def test_save_nothing(self):
        for b in ({}, {"params": {}}, {"params": [1]}, [1, 2]):
            self.assertEqual(ask("/api/params/save", b)[0], 400)

    def test_cube_silent(self):
        self.cube.alive = False
        s, r = ask("/api/params/save", {"params": {"RTL_ALT": 1}})
        self.assertEqual(s, 400)
        self.assertIn("not saved", r["message"])

    def test_preset(self):
        s, r = ask("/api/params/apply-preset", {"preset_id": "lipo_default"})
        self.assertEqual((s, r["preset_id"], r["params"]["BATT_LOW_VOLT"]), (200, "lipo_default", 14), r)
        self.assertEqual(self.cube.params["BATT_FS_LOW_ACT"], 2)
        self.assertNotIn("WARNING", r["message"])

    def test_preset_warns_about_the_solo_link(self):
        # presets.py reads /VERSION once, at the start of param_server.py: a server that started on 4.1.0 stays there
        wrong = 1 if V2 else 2
        self.cube.params["SERIAL1_PROTOCOL"] = float(wrong)
        s, r = ask("/api/params/apply-preset", {"preset_id": "lipo_default"})
        self.assertIn("WARNING: SERIAL1_PROTOCOL is %d" % wrong, r["message"])
        self.cube.params["SERIAL1_PROTOCOL"] = 2.0
        with open(self.data.name + "/VERSION", "w") as f:
            f.write("4.1.0\n3dr-controller\n")        # Open Solo 4.1.0: MAVLink 2 is right
        s, r = ask("/api/params/apply-preset", {"preset_id": "lipo_default"})
        os.remove(self.data.name + "/VERSION")
        self.assertEqual((s, "WARNING" in r["message"]), (200, False), r)
        self.assertNotIn("SERIAL1_PROTOCOL", self.cube.sets)

    def test_preset_keeps_mavlink2_ports_on_open_solo_4_1(self):
        # "Restore Solo Gimbal" sets SERIAL4 to MAVLink: 1 before Open Solo 4.1.0, 2 from 4.1.0
        for version, want in ((None, 1), ("4.1.0", 2))[V2:]:       # started on 4.1.0: only that
            if version:
                with open(self.data.name + "/VERSION", "w") as f:
                    f.write(version + "\n3dr-controller\n")
            elif os.path.exists(self.data.name + "/VERSION"):
                os.remove(self.data.name + "/VERSION")
            self.cube.params["SERIAL4_PROTOCOL"] = 5.0
            ask("/api/params/apply-preset", {"preset_id": "solo_gimbal"})
            self.assertEqual((version, self.cube.params["SERIAL4_PROTOCOL"]), (version, want))
        os.remove(self.data.name + "/VERSION")
        self.assertNotIn("SERIAL1_PROTOCOL", self.cube.sets)

    def test_preset_partly_possible(self):
        del self.cube.params["BATT_LOW_TIMER"]
        s, r = ask("/api/params/apply-preset", {"preset_id": "lipo_default"})
        self.assertEqual((s, list(r["failed"])), (400, ["BATT_LOW_TIMER"]))
        self.assertIn("BATT_LOW_VOLT", r["params"])

    def test_preset_clears_the_camera_switch_on_other_channels(self):
        self.cube.params["RC9_OPTION"] = 188.0
        s, r = ask("/api/params/apply-preset", {"preset_id": "solo_gimbal"})
        self.assertEqual((self.cube.params["RC9_OPTION"], r["params"].get("RC9_OPTION")), (0, 0), r)
        s, r = ask("/api/params/apply-preset", {"preset_id": "solo_gimbal"})
        self.assertNotIn("RC9_OPTION", r["params"])

    def test_preset_unknown(self):
        self.assertEqual(ask("/api/params/apply-preset", {"preset_id": "x"})[0], 404)

    def test_preset_list(self):
        self.assertGreater(len(ask("/api/params/presets")[1]["presets"]), 5)

    def test_zz_import_fills_the_list_only(self):
        s, r = ask("/api/params/import", {"content": "# x\nAAA 1\nBBB,2.5\n"})
        self.assertEqual(s, 200, r)
        self.assertEqual([p["value"] for p in ask("/api/params")[1]["params"]], [1, 2.5])
        self.assertEqual(self.cube.sets, [])

    def test_login(self):
        for h in ({}, {"X-Auth-Token": "wrong"}, {"X-Auth-Token": "a b"}, {"Cookie": "solo_session=wrong"}):
            self.assertEqual(ask("/api/params", headers=h)[0], 401)
            self.assertEqual(ask("/api/params/save", {"params": {"RTL_ALT": 1}}, headers=h)[0], 401)
        for h in ({"Authorization": "Bearer secret1"}, {"Cookie": "a=b; solo_session=secret1"}):
            self.assertEqual(ask("/api/params/presets", headers=h)[0], 200)
        self.assertEqual(ask("/api/params/presets?token=secret1", headers={})[0], 200)
        # another web page can't change anything through the cookie
        self.assertEqual(ask("/api/params/save", {"params": {"RTL_ALT": 1}}, headers={"Cookie": "solo_session=secret1"})[0], 401)
        self.assertEqual(self.cube.sets, [])

    def test_progress_does_not_ask_the_solo_every_time(self):
        ask("/api/params/fetch-status")
        n = Web.checks
        for _ in range(20):
            self.assertEqual(ask("/api/params/fetch-status")[0], 200)
        self.assertLessEqual(Web.checks - n, 1)

    def test_one_job_at_a_time(self):
        self.cube.ftp = False
        out = []
        t = threading.Thread(target=lambda: out.append(ask("/api/params/fetch-live", {}, timeout=200)))
        t.start()
        time.sleep(1.5)
        self.assertTrue(ask("/api/params/fetch-status")[1]["active"])
        self.assertEqual(ask("/api/params/save", {"params": {"RTL_ALT": 1}})[0], 409)
        t.join()
        self.assertEqual(out[0][0], 200, out)

    def test_waits_for_jobs_on_the_solo(self):
        Web.busy = "A gimbal firmware update is running"
        for p, b in (("/api/params/save", {"params": {"RTL_ALT": 1}}), ("/api/params/fetch-live", {}), ("/api/calib/imu/start", {}),
                     ("/api/calib/compass/start", {}), ("/api/calib/reboot", {}), ("/api/params/reset-defaults", {"confirm": "RESET"})):
            s, r = ask(p, b)
            self.assertEqual((s, r["message"]), (409, Web.busy + ". Wait until it has finished."), p)
        self.assertEqual(self.cube.sets, [])

    def wait(self, path, done, secs=60):
        for _ in range(secs * 2):
            r = ask(path)[1]
            if done(r):
                return r
            time.sleep(0.5)
        self.fail("%s: %s" % (path, r))

    def test_calibration(self):
        self.assertFalse(ask("/api/calib/status")[1]["is_running"])
        self.assertEqual(ask("/api/calib/imu/continue", {})[0], 400)
        self.assertEqual(ask("/api/cube/busy", headers={})[1], {"busy": None})
        s, r = ask("/api/calib/imu/start", {})
        self.assertEqual(s, 200, r)
        self.assertEqual(ask("/api/cube/busy", headers={})[1], {"busy": "A calibration is running"})
        # nothing else gets to the Cube meanwhile
        for p, b in (("/api/params/save", {"params": {"RTL_ALT": 1}}), ("/api/calib/compass/start", {}), ("/api/calib/imu/start", {}),
                     ("/api/params/reset-defaults", {"confirm": "RESET"})):
            self.assertEqual(ask(p, b)[0], 409, p)
        self.wait("/api/calib/status", lambda r: self.cube.commands)
        self.assertEqual(ask("/api/calib/cancel", {})[0], 200)
        self.wait("/api/calib/status", lambda r: not r["is_running"])
        self.assertEqual(ask("/api/cube/busy", headers={})[1], {"busy": None})
        self.assertIn(241, self.cube.commands)                      # MAV_CMD_PREFLIGHT_CALIBRATION

    def test_reset_all_parameters(self):
        self.assertFalse(ask("/api/params/reset-defaults/status")[1]["running"])
        self.assertEqual(ask("/api/params/reset-defaults", {"confirm": "no"})[0], 400)
        self.assertEqual(self.cube.commands, [])
        self.assertEqual(ask("/api/params/reset-defaults/backup")[0], 404)
        s, r = ask("/api/params/reset-defaults", {"confirm": "RESET"})
        self.assertEqual(s, 200, r)
        self.assertEqual(ask("/api/cube/busy", headers={})[1], {"busy": "All parameters are being reset to defaults"})
        self.assertEqual(ask("/api/params/fetch-live", {})[0], 409)
        self.wait("/api/params/reset-defaults/status", lambda r: not r["running"], 200)
        self.assertIn(245, self.cube.commands)                      # MAV_CMD_PREFLIGHT_STORAGE
        s, text = ask("/api/params/reset-defaults/backup")
        self.assertEqual((s, "SIM_0007" in text), (200, True))
        self.assertTrue(os.listdir(self.data.name + "/params/backups"))

    def test_reset_keeps_mavlink2_on_open_solo_4_1(self):
        # The reset puts the Solo's link back: MAVLink 1 before Open Solo 4.1.0, from 4.1.0 MAVLink 2 stays.
        # (The simulated Cube does not reboot, so the reset's own steps run here with stand-ins.)
        code = """if 1:
            import os, sys
            sys.path.insert(0, %r); sys.path.insert(0, %r)
            import param_server as p
            p.lazy_pymavlink()
            sys.modules["param_mgr"] = None      # its import would write a parameter file next to it
            import param_reset as r
            base = list(r.SOLO_ESSENTIALS)
            for version, want in ((None, 1), ("4.0.0", 1), ("4.1.0", 2), ("4.2.1", 2)):
                f = os.environ["PARAM_OS_VERSION"] = sys.argv[1]
                if version:
                    open(f, "w").write(version + "\\n3dr-controller\\n")
                elif os.path.exists(f):
                    os.remove(f)
                p.OS_VERSION = f
                r.SOLO_ESSENTIALS = p.solo_essentials(base)
                j, wrote = r.ParamResetJob(), {}
                j.read_fn = lambda mav, n, timeout=0: {"SERIAL1_PROTOCOL": 2, "SERIAL1_BAUD": 921, "MAV_SYSID": 1}.get(n)
                j.write_fn = lambda mav, n, v, timeout=0: wrote.update({n: v}) or True
                j._apply_essentials(None)
                assert wrote == ({} if want == 2 else {"SERIAL1_PROTOCOL": 1}), (version, wrote)
            assert r.SOLO_ESSENTIALS[1:] == base[1:]
            print("ok")
        """ % (os.path.dirname(SERVER), os.path.join(os.path.dirname(SERVER), "..", "lib", "swu"))
        out = subprocess.check_output([sys.executable, "-B", "-c", code, self.data.name + "/V2"], text=True)
        self.assertIn("ok", out)

    def test_utility_without_those_tools(self):
        Web.no_tools = True
        self.assertEqual(ask("/api/params/save", {"params": {"RTL_ALT": 2000}})[0], 200)

    def test_solo_away(self):
        time.sleep(5.1)         # no remembered login
        for r in (ask("/api/params"), ask("/api/params/save", {"params": {"RTL_ALT": 1}})):
            self.assertEqual((r[0], r[1]["message"]), (503, "The controller's web pages are still starting."))
        self.assertEqual(self.cube.sets, [])


if __name__ == "__main__":
    unittest.main()
