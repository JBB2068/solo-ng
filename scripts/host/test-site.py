#!/usr/bin/env python3
"""Solo Web Utility split in two, end to end: web_front, site_server.py and param_server.py as on the controller,
and the Solo's part (package/drone/, from build/out/controller/share/solo-drone.tar.gz) behind them. ssh between the
two is replaced by a folder for each.

    sudo unshare -n sh -c "ip link set lo up; python3 scripts/host/test-site.py build/web_front/web_front"

Run it only like that, as root and cut off from every network. PYTHONPATH must have pymavlink.
Needs build/out/controller/share/ (make-drone-package.py).
"""
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..", "..")
SHARE = os.path.join(REPO, "build/out/controller/share")
BIN = os.path.join(REPO, "target-root/opt/solo-openipc/bin")
FRONT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and os.path.exists(sys.argv[1]) else ""
T = tempfile.mkdtemp(prefix="site-test-")
PORT, SOLO, SITE, PARAMS = 18080, 18010, 18094, 18092
EXT = T + "/solo/extSettings.conf"
TOKEN = [""]

# In place of ssh to the Solo (solo_holds.run) and to the controller (controller_ssh): a shell here
SOLO_HOLDS = '''
import os, subprocess
EXT_CONF = %r
class SoloError(Exception): pass
def run(cmd, data=b""):
    if os.path.exists(%r): raise SoloError("no Solo")
    p = subprocess.run(["sh", "-c", cmd.replace("/log/SoloWebUtility2", %r)], input=data, capture_output=True)
    if p.returncode: raise SoloError(p.stderr.decode())
    return p.stdout.decode()
''' % (EXT, T + "/ssh-off", T + "/solo/app")


def call(path, body=None, port=PORT, headers=None, raw=False, token=True):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        h = {"X-Auth-Token": TOKEN[0]} if token else {}
        h.update(headers or {})
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), h)
        r = c.getresponse()
        d = r.read()
        return (r.status, r, d) if raw else (r.status, json.loads(d))
    finally:
        c.close()


def up(port):
    for _ in range(150):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise SystemExit("nothing on port %d" % port)


class Site(unittest.TestCase):
    procs = {}

    @classmethod
    def go(cls, name, args, port, **env):
        with open(T + "/" + name + ".log", "a") as log:
            cls.procs[name] = subprocess.Popen(args, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1", **env),
                                               stdout=log, stderr=log, cwd="/")
        up(port)

    @classmethod
    def end(cls, name):
        p = cls.procs.pop(name)
        p.send_signal(signal.SIGTERM)
        p.wait()

    @classmethod
    def site(cls):
        cls.go("site", [sys.executable, T + "/ng/bin/site_server.py"], SITE, SITE_PORT=str(SITE), SITE_DATA=T + "/data",
               SITE_PAGES=SHARE + "/site", SWU_SOLO="127.0.0.1:%d" % SOLO, SWU_CUBE_JOBS="127.0.0.1:%d" % PARAMS)

    @classmethod
    def solo(cls):
        cls.go("solo", [sys.executable, T + "/solo/app/solo_web_app.py", str(SOLO)], SOLO,
               SOLO_PART_CONTROLLER="127.0.0.1:%d" % PORT, SOLO_PART_KEEP=T + "/keep", SOLO_PART_KEEP_S="1")

    @classmethod
    def setUpClass(cls):
        shutil.copytree(BIN, T + "/ng/bin")
        shutil.copytree(BIN + "/../lib/swu", T + "/ng/lib/swu")
        with open(T + "/ng/bin/solo_holds.py", "w") as f:
            f.write(SOLO_HOLDS)
        with tarfile.open(SHARE + "/solo-drone.tar.gz") as t:
            t.extractall(T + "/x", filter="data")
        os.makedirs(T + "/solo")
        shutil.copytree(T + "/x/solo-drone/files", T + "/solo/app")
        cls.password()
        cls.site()
        cls.go("params", [sys.executable, T + "/ng/bin/param_server.py"], PARAMS, PARAM_PORT=str(PARAMS), PARAM_DATA=T + "/params",
               PARAM_CUBE="udpout:127.0.0.1:14999", SWU_SOLO="127.0.0.1:%d" % SOLO, SWU_SITE="127.0.0.1:%d" % SITE)
        cls.go("front", [FRONT, "--listen", "127.0.0.1", "--port", str(PORT), "--solo", "127.0.0.1:%d" % SOLO, "--site", str(SITE),
                         "--params", str(PARAMS), "--cockpit", "18093", "--mode-file", T + "/no-mode"], PORT)
        cls.solo()

    @classmethod
    def password(cls):
        """The owner's password, as the whole Utility on the Solo kept it."""
        code = "import sys; sys.path.insert(0, %r); import auth; print(auth.change_password('sololink', 'my-own-pw'))" % (T + "/old")
        os.makedirs(T + "/old")
        shutil.copy(T + "/ng/lib/swu/auth.py", T + "/old/")
        subprocess.run([sys.executable, "-c", code], check=True, stdout=subprocess.DEVNULL)
        shutil.copy(T + "/old/auth.json", T + "/solo/app/auth.json")

    @classmethod
    def tearDownClass(cls):
        for n in list(cls.procs):
            cls.end(n)

    def setUp(self):
        if not TOKEN[0]:
            for _ in range(50):                 # the takeover is in the background
                if os.path.exists(T + "/data/taken-over"):
                    break
                time.sleep(0.2)
            s, r = call("/api/auth/login", {"password": "my-own-pw"}, token=False)
            self.assertEqual((s, r.get("success"), r.get("default_password")), (200, True, False), r)
            TOKEN[0] = r["token"]

    def log(self, name):
        with open(T + "/" + name + ".log") as f:
            return f.read()

    # ---------------------------------------------------------------------- pages
    def test_pages(self):
        s, r, d = call("/", raw=True, token=False)
        self.assertEqual((s, r.getheader("Content-Type")), (200, "text/html"))
        with open(SHARE + "/site/index.html", "rb") as f:
            self.assertEqual(d, f.read())
        self.assertEqual(call("/", raw=True, headers={"If-None-Match": r.getheader("ETag")})[0], 304)
        for p, t in (("/app.js?v=1", "application/javascript"), ("/style.css", "text/css"), ("/static/app.js", "application/javascript"),
                     ("/sololink_viewer.apk", "application/vnd.android.package-archive")):
            s, r, x = call(p, raw=True, token=False)
            self.assertEqual((s, r.getheader("Content-Type"), int(r.getheader("Content-Length"))), (200, t, len(x)), p)
        for p in ("/nothing", "/../../etc/passwd", "/%2e%2e/auth.json", "//etc/passwd"):
            self.assertEqual(call(p, raw=True, token=False)[2], d, p)
        s, r, _ = call("/generate_204", raw=True, token=False)
        self.assertEqual((s, r.getheader("Location")), (302, "http://10.1.1.1/"))
        self.assertEqual(call("/api/version", token=False)[1]["version"], call("/api/version", token=False, port=SOLO)[1]["version"])

    def test_every_file_the_page_asks_for_is_there(self):
        import re
        with open(SHARE + "/site/index.html", encoding="utf-8") as f:
            text = f.read()
        names = [n.split("?")[0].lstrip("/") for n in re.findall(r'<(?:script|link|img)[^>]*(?:src|href)="([^":#]+)"', text)]
        self.assertGreater(len(names), 3)
        for n in names:
            self.assertTrue(os.path.isfile(SHARE + "/site/" + n), n)

    # ---------------------------------------------------------------------- login
    def test_login(self):
        self.assertEqual(call("/api/auth/check")[1], {"authenticated": True, "default_password": False})
        for p in ("/api/controller/config", "/api/params", "/api/flash/status", "/api/wifi/status", "/api/logviewer/flightlogs",
                  "/api/calib/status"):
            self.assertEqual(call(p, token=False)[0], 401, p)
            self.assertEqual(call(p, headers={"X-Auth-Token": "f" * 48})[0], 401, p)
        for p in ("/api/flash/start", "/api/gimbal/start", "/api/wifi/connect", "/api/params/save", "/api/controller/reset"):
            self.assertEqual(call(p, {}, token=False)[0], 401, p)
            self.assertEqual(call(p, {}, token=False, headers={"Cookie": "solo_session=" + TOKEN[0]})[0], 401, p)
        self.assertEqual(call("/api/flash/status", token=False, headers={"Cookie": "solo_session=" + TOKEN[0]})[0], 200)
        self.assertEqual(call("/api/flash/status?token=" + TOKEN[0], token=False)[0], 200)
        self.assertEqual(call("/api/flash/status", token=False, headers={"Authorization": "Bearer " + TOKEN[0]})[0], 200)

    def test_zz_wrong_passwords_and_a_new_one(self):
        self.assertEqual(call("/api/auth/login", {"password": "sololink"}, token=False)[0], 401)
        s, r = call("/api/auth/change-password", {"old_password": "nope", "new_password": "x1234567"})
        self.assertEqual(s, 400)
        s, r = call("/api/auth/change-password", {"old_password": "my-own-pw", "new_password": "another-pw"})
        self.assertEqual(s, 200, r)
        old, TOKEN[0] = TOKEN[0], r["token"]
        self.assertEqual(call("/api/controller/config", headers={"X-Auth-Token": old})[0], 401)
        self.assertEqual(call("/api/flash/status", headers={"X-Auth-Token": old})[0], 401)
        self.assertEqual(call("/api/flash/status")[0], 200)
        # a restart keeps both, and the Solo's old password doesn't come back
        self.end("site")
        self.site()
        self.assertEqual(call("/api/flash/status")[0], 200)
        for i in range(4):
            call("/api/auth/login", {"password": "x%d" % i}, token=False)
        s, r = call("/api/auth/login", {"password": "another-pw"}, token=False)
        if s == 200:
            call("/api/auth/login", {"password": "x"}, token=False)
        for i in range(6):
            s, r = call("/api/auth/login", {"password": "x%d" % i}, token=False)
        self.assertEqual(s, 429, r)
        self.assertEqual(oct(os.stat(T + "/data").st_mode & 0o777), "0o700")

    # ---------------------------------------------------------------------- what the Solo answers
    def test_solo_part(self):
        time.sleep(2.1)                         # the answer from before is kept 2 s
        s, r = call("/api/status", token=False)
        self.assertEqual((s, r["copter_online"], r["solo_part_old"]), (200, True, False))
        self.assertIn("disk_free_mb", r)
        self.assertEqual(call("/api/busy", token=False)[1], {"busy": None})
        for p, key in (("/api/flash/status", "is_flashing"), ("/api/gimbal/status", "running"), ("/api/golden/status", "running"),
                       ("/api/pair/status", None), ("/api/firmware/status", None), ("/api/logviewer/flightlogs", "logs"),
                       ("/api/flash/firmware?cube_type=solo", "success")):
            s, r = call(p)
            self.assertEqual(s, 200, (p, r))
            if key:
                self.assertIn(key, r, p)
        s, r, d = call("/api/logs/download", raw=True)
        self.assertEqual((s, d[:2], r.getheader("Content-Type")), (200, b"PK", "application/zip"))
        self.assertEqual(call("/api/flash/nothing")[0], 404)
        self.assertEqual(call("/api/flash/nothing", {})[0], 404)
        self.assertEqual(call("/api/logviewer/controller/install", {})[0], 404)
        self.assertEqual(call("/api/flash/reset", {})[0], 200)
        self.assertEqual(call("/api/flash/upload-apj", {"filename": "x.apj", "content": "{}"})[0], 400)
        self.assertNotIn("unavailable", self.log("solo"))

    def test_solo_page_points_to_the_controller(self):
        s, r, d = call("/", raw=True, port=SOLO)
        self.assertEqual(s, 200)                # nothing on 10.1.1.1:80 here
        self.assertIn(b"http://10.1.1.1/", d)

    def test_solo_waits_for_the_controllers_work_on_the_cube(self):
        s, r = call("/api/calib/compass/start", {})     # no Cube here: it looks for one for a few seconds
        self.assertEqual(s, 200, r)
        for p in ("/api/flash/start", "/api/gimbal/start", "/api/firmware/update", "/api/golden/start"):
            s, r = call(p, {"install_mode": "cube_only"})
            self.assertEqual((s, r["message"]), (409, "A calibration is running. Wait until it has finished."), p)
        for _ in range(60):
            if not call("/api/calib/status")[1]["is_running"]:
                break
            time.sleep(0.5)
        self.assertEqual(call("/api/site/login", port=SITE)[1], {"authenticated": True, "busy": None})

    def test_full_install_only_with_the_controller_saved(self):
        s, r = call("/api/flash/start", {"install_mode": "full"})       # no controller to log in to here
        self.assertEqual(s, 409, r)
        self.assertIn("Nothing was changed", r["message"])
        self.assertFalse(call("/api/flash/status")[1]["is_flashing"])

    def test_solo_away(self):
        self.end("solo")
        try:
            time.sleep(2.1)
            self.assertEqual(call("/", raw=True)[0], 200)
            s, r = call("/api/status")
            self.assertEqual((s, r["copter_online"], r["paired"]), (200, False, False))
            self.assertEqual(call("/api/controller/definitions")[0], 200)
            self.assertEqual(call("/api/params")[0], 200)
            self.assertEqual(call("/api/params/save", {"params": {"A": 1}})[0], 503)
            with self.assertRaises((ConnectionError, http.client.HTTPException)):
                call("/api/flash/status")
        finally:
            self.solo()

    def test_controller_not_answering_the_solo(self):
        self.end("site")
        try:
            time.sleep(3.1)
            self.assertEqual(call("/api/flash/status", port=SOLO)[0], 503)
            self.assertEqual(call("/api/flash/start", {}, port=SOLO)[0], 503)
            self.assertEqual(call("/api/busy", port=SOLO)[0], 200)
        finally:
            self.site()

    # ---------------------------------------------------------------------- controller buttons
    def test_controller_buttons(self):
        stock = "[extFunctions]\n4,7 = -1, 5, -1\n"
        with open(EXT, "w") as f:
            f.write(stock)
        self.assertIn("buttons", json.dumps(call("/api/controller/definitions")[1]).lower())
        s, r = call("/api/controller/config")
        self.assertEqual((s, r["is_live"], r["solo_connected"], r["raw_text"]), (200, True, True, stock))
        s, r = call("/api/controller/config", {"raw_text": stock + "5,7 = 1, -1, -1\r\n"})
        self.assertTrue(r["success"], r)
        with open(EXT) as f:
            self.assertEqual(f.read(), stock + "5,7 = 1, -1, -1\n")
        with open(EXT + ".backup") as f:
            self.assertEqual(f.read(), stock)
        m = call("/api/controller/config")[1]["mappings"]
        s, r = call("/api/controller/config", {"mappings": m, "timeOffsetHrs": "None"})
        self.assertTrue(r["success"], r)
        self.assertEqual(call("/api/controller/config")[1]["mappings"], m)
        self.assertFalse(call("/api/controller/config", {"raw_text": "rubbish"})[1]["success"])
        self.assertFalse(call("/api/controller/config", {})[1]["success"])
        self.assertTrue(call("/api/controller/reset", {})[1]["success"])
        open(T + "/ssh-off", "w").close()               # the Solo is off: the last one read is shown, nothing is saved
        try:
            r = call("/api/controller/config")[1]
            self.assertEqual((r["is_live"], "[extFunctions]" in r["raw_text"]), (False, True))
            self.assertFalse(call("/api/controller/config", {"raw_text": stock})[1]["success"])
        finally:
            os.remove(T + "/ssh-off")

    def test_zzz_no_errors_in_the_logs(self):
        for n in ("site", "solo", "params"):
            self.assertNotIn("Traceback", self.log(n), n)


class Keep(unittest.TestCase):
    """controller_keep.py: save before a Full Install, put back after it. The "controller" is a folder."""

    @classmethod
    def setUpClass(cls):
        os.environ.update(SOLO_PART_KEEP=T + "/keep2", SOLO_PART_KEEP_S="0.2")
        with tarfile.open(SHARE + "/solo-drone.tar.gz") as t:
            t.extractall(T + "/y", filter="data")
        sys.path.insert(0, T + "/y/solo-drone/files")
        import controller_keep as K
        cls.K, cls.C = K, T + "/ctl"
        K.controller_ssh.ensure_authorized = lambda force=False: (cls.reach, "ok" if cls.reach else "no way in")

        def local(cmd):
            for p in ("/opt/solo-openipc", "/VERSION", "/log/solo-ng-keep"):
                cmd = cmd.replace(p, cls.C + p)
            return cmd.replace("reboot", "echo reboot >> %s/reboots" % cls.C)
        K.controller_ssh.ssh_args = lambda cmd, batch: ["sh", "-c", local(cmd)]

        def run(cmd, data=None, timeout=60):
            if not cls.reach:
                return 255, "unreachable"
            p = subprocess.run(["sh", "-c", local(cmd)], input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            return p.returncode, p.stdout.decode()
        K.controller_ssh.run = run

    def setUp(self):
        shutil.rmtree(self.C, ignore_errors=True)
        shutil.rmtree(T + "/keep2", ignore_errors=True)
        type(self).reach = True
        os.makedirs(self.C + "/opt/solo-openipc")
        os.makedirs(self.C + "/log")
        self.put("VERSION", "4.0.0\ncontroller\n")
        self.put("opt/solo-openipc/VERSION", "v1\n")
        pkg = "solo-ng-controller"
        back = 'mkdir -p %s/opt/solo-openipc && echo v1 > %s/opt/solo-openipc/VERSION' % (self.C, self.C)
        self.put("opt/solo-openipc/own-package.sh",
                 'W=$(mktemp -d); mkdir $W/%s; cd $W/%s; for f in VERSION install.sh MANIFEST.md5; do echo x > $f; done\n'
                 "echo '%s' > put-back.sh; cd ..; tar czf - %s; rm -rf $W\n" % (pkg, pkg, back, pkg))

    def put(self, name, text):
        with open(self.C + "/" + name, "w") as f:
            f.write(text)

    def wait(self, fn, secs=8):
        end = time.time() + secs
        while time.time() < end:
            if fn():
                return True
            time.sleep(0.1)
        return False

    def test_save_and_put_back(self):
        K = self.K
        ok, msg = K.save()
        self.assertTrue(ok, msg)
        self.assertIn("comes back", msg)
        self.assertEqual(oct(os.stat(K.DIR).st_mode & 0o777), "0o700")
        armed = [True]
        shutil.rmtree(self.C + "/opt")          # the Full Install; first the old system version is still seen, then no link
        self.put("VERSION", "3.0.0\ncontroller\n")
        K.start(lambda: armed[0])
        time.sleep(1)
        type(self).reach = False
        time.sleep(1)
        type(self).reach = True
        self.put("VERSION", "4.1.0\ncontroller\n")
        time.sleep(1)
        self.assertFalse(os.path.exists(self.C + "/opt"))       # armed: not now
        armed[0] = False
        self.assertTrue(self.wait(lambda: not os.path.exists(K.FILE)))
        self.assertTrue(os.path.exists(self.C + "/opt/solo-openipc/VERSION"))
        self.assertFalse(os.path.exists(self.C + "/log/solo-ng-keep"))
        self.assertTrue(self.wait(lambda: os.path.exists(self.C + "/reboots")))

    def test_install_that_never_happened(self):
        self.assertTrue(self.K.save()[0])
        self.K.BACK_S = 1.0
        self.K.start(lambda: False)
        self.assertTrue(self.wait(lambda: not os.path.exists(self.K.FILE)))
        self.assertFalse(os.path.exists(self.C + "/reboots"))

    def test_a_controller_without_our_programs(self):
        shutil.rmtree(self.C + "/opt")
        self.assertEqual(self.K.save(), (True, ""))
        self.assertFalse(os.path.exists(self.K.FILE))

    def test_not_saved(self):
        self.put("opt/solo-openipc/own-package.sh", "echo no room >&2; echo rubbish; exit 1\n")
        ok, msg = self.K.save()
        self.assertEqual((ok, "no room" in msg), (False, True), msg)
        type(self).reach = False
        self.assertEqual(self.K.save(), (False, "no way in"))
        self.assertFalse(os.path.exists(self.K.FILE))


if __name__ == "__main__":
    if os.geteuid() or [n for _, n in socket.if_nameindex() if n not in ("lo", "tunl0", "sit0")] or not FRONT:
        sys.exit("run it as root in a network of its own, with web_front (see the top of this file)")
    try:
        unittest.main(verbosity=1)
    finally:
        if os.environ.get("KEEP_LOGS"):
            for n in ("site", "solo", "params"):
                print("=====", n)
                print(open(T + "/" + n + ".log").read()[-3000:])
        shutil.rmtree(T, ignore_errors=True)
