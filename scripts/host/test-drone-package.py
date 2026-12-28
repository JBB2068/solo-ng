#!/usr/bin/env python3
"""The drone package from the controller's side to the Solo's: bin/drone_pkg.py and package/drone/, with a
folder standing in for the Solo, a small stand-in for init, and the real program started from it.

    sudo unshare -n sh -c "ip link set lo up; python3 scripts/host/test-drone-package.py"     (Linux, root)

Run it only like that, cut off from every network. PYTHONPATH must have what the Utility imports.
Needs build/out/controller/share/solo-drone.* (make-drone-package.py).
"""
import glob
import hashlib
import io
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..", "..")
BIN = os.path.join(REPO, "target-root", "opt", "solo-openipc", "bin")
SHARE = os.path.join(REPO, "build", "out", "controller", "share")
T = tempfile.mkdtemp(prefix="drone-test-")
R = T + "/solo"
os.environ.update(SOLO_DRONE_ROOT=R, SOLO_DRONE_WAIT="40", PATH=T + "/bin:" + os.environ["PATH"], PYTHONDONTWRITEBYTECODE="1",
                  SOLO_DRONE_RESTART="for p in $(pgrep -f 'SoloWebUtility2/solo_web_app.py'); do kill $p; done")
os.makedirs(T + "/bin")
# The Solo has Python 2.7, this is 3: pixhawk.py (Open Solo's own, Python 2 only) can't be compiled here.
with open(T + "/bin/python", "w") as f:
    f.write('#!/bin/sh\n[ "$1" = -c ] && case "$3" in */bin/pixhawk.py) exit 0;; esac\nexec %s "$@"\n' % sys.executable)
os.chmod(T + "/bin/python", 0o755)
sys.path.insert(0, BIN)
sys.path.insert(0, os.path.join(REPO, "target-root", "opt", "solo-openipc", "web"))
import types                                                        # noqa: E402
stub = types.ModuleType("settings_server")
stub.read_conf, stub.write_conf, stub.validate = dict, (lambda c: None), (lambda d: d)
sys.modules["settings_server"] = stub
import drone_pkg as D                                               # noqa: E402
import solo_holds as H                                              # noqa: E402

STOCK = "RSSI:4:respawn:rssi_send\nmxc::respawn:/etc/init.d/rc_mxc.S\n"
APP = R + "/log/SoloWebUtility2"


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def get(path):
    with open(path) as f:
        return f.read()


class Init(threading.Thread):
    """Keeps the Utility running while its inittab line is there, as init does."""
    def __init__(self):
        threading.Thread.__init__(self, daemon=True)
        self.p, self.off = None, False

    def run(self):
        while True:
            want = not self.off and os.path.exists(R + "/etc/inittab") and "\nSWU:" in get(R + "/etc/inittab")
            if want and (self.p is None or self.p.poll() is not None):
                log = open(T + "/app.log", "a")
                self.p = subprocess.Popen([T + "/bin/python", APP + "/solo_web_app.py", "80"], stdout=log, stderr=log)
            elif not want and self.p is not None and self.p.poll() is None:
                self.p.kill()
                self.p.wait()
            time.sleep(0.5)


class Telemetry(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self, daemon=True)
        self.armed = False

    def run(self):
        import menu
        s, m = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), menu.Mav(1, 1)
        while True:
            if self.armed is not None:
                s.sendto(m.frame(0, 50, struct.pack("<IBBBBB", 5, 2, 3, 209 if self.armed else 81, 4, 3)), ("127.0.0.1", 14583))
            time.sleep(0.3)


def page(path="/api/version"):
    try:
        return urllib.request.urlopen("http://127.0.0.1" + path, timeout=3).read().decode()
    except OSError:
        return ""


def repack(change):
    """The package with some of its files changed, its own checksums right again."""
    with tarfile.open(SHARE + "/solo-drone.tar.gz") as t:
        files = {m.name[len("solo-drone/"):]: t.extractfile(m).read() for m in t.getmembers()}
    files.pop("MANIFEST.md5")
    change(files)
    files["MANIFEST.md5"] = "".join("%s  %s\n" % (hashlib.md5(v).hexdigest(), k) for k, v in sorted(files.items())).encode()
    d = tempfile.mkdtemp(dir=T)
    with tarfile.open(d + "/solo-drone.tar.gz", "w:gz") as t:
        for k, v in files.items():
            i = tarfile.TarInfo("solo-drone/" + k)
            i.size, i.mode = len(v), 0o755
            t.addfile(i, io.BytesIO(v))
    put(d + "/solo-drone.md5", hashlib.md5(open(d + "/solo-drone.tar.gz", "rb").read()).hexdigest())
    put(d + "/solo-drone.version", files["VERSION"].decode())
    return d


INIT, TELEM = Init(), Telemetry()


class DronePackage(unittest.TestCase):
    def setUp(self):
        INIT.off = True
        time.sleep(0.8)
        shutil.rmtree(R, ignore_errors=True)
        for d in ("log", "usr/bin", "home/root", "etc", "tmp"):
            os.makedirs(R + "/" + d)
        put(R + "/VERSION", "4.0.0\n3dr-solo-imx6solo-3dr-1080p-20200126180017\nOpen Solo 4.0.0\n")
        put(R + "/etc/inittab", STOCK)
        put(R + "/etc/rc.local", "#!/bin/sh -e\nexit 0\n")
        D.SHARE, D.STATE = SHARE, T + "/state.json"
        if os.path.exists(D.STATE):
            os.remove(D.STATE)
        self.down, self.cmds = 0, []
        TELEM.armed = False

        def args(cmd):
            self.cmds.append(cmd)
            if self.down > time.time():
                raise H.SoloError("Solo not answering")
            return ["sh", "-c", cmd], dict(os.environ)
        H.ssh_args = args
        INIT.off = False

    def do(self, action):
        sys.argv = ["drone_pkg.py", action]
        rc = D.main()
        s = D.state()
        self.assertEqual((rc == 0, s["busy"]), (s["ok"], False))
        return s

    def installed(self, version=None):
        self.assertEqual(get(APP + "/DRONE_PACKAGE").strip(), version or D.read("solo-drone.version"))
        self.assertIn('"1.3.2"', page())
        self.assertEqual(get(R + "/etc/inittab").count("\nSWU:"), 1)
        self.assertTrue(get(R + "/etc/inittab").startswith(STOCK))
        for l in ("/usr/bin", "/home/root"):
            self.assertEqual(os.readlink(R + l + "/SoloWebUtility2"), "/log/SoloWebUtility2")
        self.assertFalse(os.path.exists(APP + ".new"))

    def earlier(self, where=APP):
        """An earlier Utility put there by the PC tools, with the owner's data."""
        with tarfile.open(SHARE + "/solo-drone.tar.gz") as t:
            t.extractall(T + "/x", filter="data")
        shutil.copytree(T + "/x/solo-drone/files", where)
        put(where + "/auth.json", '{"mine": 1}')
        put(where + "/solo.param", "MINE,1\n")
        put(where + "/backups/a.conf", "b")
        put(where + "/old_module.py", "x = 1\n")
        put(R + "/etc/inittab", STOCK + "\nSWU:345:respawn:/usr/bin/python /usr/bin/SoloWebUtility2/solo_web_app.py\n")

    def test_install_update_remove(self):
        self.assertEqual(D.status()["package"], "")
        s = self.do("install")
        self.assertEqual(s["text"], "Installed: " + D.read("solo-drone.version"))
        self.installed()
        self.assertFalse(glob.glob(R + "/log/solo-drone-pkg*") + glob.glob(R + "/log/solo-drone.tgz"))
        put(APP + "/auth.json", '{"mine": 2}')
        for _ in range(3):
            self.assertTrue(self.do("install")["ok"])
            time.sleep(1)
        self.installed()
        self.assertEqual(get(APP + "/auth.json"), '{"mine": 2}')
        self.assertEqual(len(glob.glob(R + "/log/solo-drone-backup/SoloWebUtility2-*")), 2)
        self.assertEqual(self.do("remove")["text"], "Removed from the Solo")
        time.sleep(1)
        self.assertEqual(page(), "")
        self.assertNotIn("solo_web_app", get(R + "/etc/inittab"))
        self.assertTrue(get(R + "/etc/inittab").startswith(STOCK))
        self.assertFalse(os.path.lexists(APP) or os.path.lexists(R + "/usr/bin/SoloWebUtility2"))
        self.assertEqual(get(R + "/log/solo-drone-backup/removed/auth.json"), '{"mine": 2}')
        self.assertIn("nothing to remove", self.do("remove")["text"])

    def test_over_an_earlier_utility(self):
        self.earlier()
        put(R + "/etc/rc.local", "#!/bin/sh -e\nnohup /usr/bin/python /log/SoloWebUtility/solo_web_app.py 80 &\nexit 0\n")
        self.assertEqual((D.status()["package"], D.status()["utility"]), ("", get("build/out/controller/share/solo-drone.version").split("-")[0]))
        self.assertTrue(self.do("install")["ok"])
        self.installed()
        self.assertEqual((get(APP + "/auth.json"), get(APP + "/solo.param"), get(APP + "/backups/a.conf")),
                         ('{"mine": 1}', "MINE,1\n", "b"))
        self.assertFalse(os.path.exists(APP + "/old_module.py"))
        rc = get(R + "/etc/rc.local")                        # the old start line out, the new one in
        self.assertEqual((rc.count("\n"), "nohup" in rc, rc.count("# solo-drone")), (3, False, 1))

    def test_over_the_copy_in_an_open_solo_image(self):
        self.earlier(R + "/usr/bin/SoloWebUtility2")
        self.assertTrue(self.do("install")["ok"])
        self.installed()
        self.assertEqual(get(APP + "/auth.json"), '{"mine": 1}')

    def test_open_solo_update_takes_the_start_line(self):
        """4.1.0 installs; its update deletes the changed inittab: the next start puts the line back, once."""
        put(R + "/VERSION", "4.1.0\n3dr-solo-imx6solo-3dr-1080p-20261222010738\n")
        self.assertTrue(self.do("install")["ok"])
        self.installed()
        rc = get(R + "/etc/rc.local").splitlines()
        self.assertEqual((rc[0], rc[-1], sum("keep-start.sh" in l for l in rc)), ("#!/bin/sh -e", "exit 0", 1))
        self.assertTrue(self.do("install")["ok"])
        self.assertEqual(get(R + "/etc/rc.local").count("# solo-drone"), 1)
        start = ["sh", APP + "/keep-start.sh"]
        before = os.stat(R + "/etc/inittab").st_ino
        subprocess.check_call(start)                          # nothing missing: not written
        self.assertEqual(os.stat(R + "/etc/inittab").st_ino, before)
        put(R + "/etc/inittab", STOCK)
        time.sleep(1.5)
        self.assertEqual(page(), "")
        subprocess.check_call(start)
        time.sleep(3)
        self.installed()
        self.assertTrue(self.do("remove")["ok"])
        self.assertEqual(get(R + "/etc/rc.local"), "#!/bin/sh -e\nexit 0\n")

    def test_open_solo_420(self):
        put(R + "/VERSION", "4.2.0\n3dr-solo-imx6solo-3dr-1080p-20261222010738\n")
        self.assertTrue(self.do("install")["ok"])
        self.installed()

    def test_remove_an_earlier_utility(self):
        self.earlier()
        self.assertTrue(self.do("remove")["ok"])
        self.assertFalse(os.path.exists(APP))

    def test_new_version_does_not_start(self):
        self.do("install")
        good = D.read("solo-drone.version")

        def broken(f):
            f["files/solo_web_app.py"] = b"import sys\nsys.exit(1)\n"
            f["VERSION"] = b"9.9-broken\n"
        D.SHARE = repack(broken)
        s = self.do("install")
        self.assertEqual((s["ok"], s["text"]), (False, "On the Solo: the new version did not start, so the earlier one is back"))
        time.sleep(4)
        self.installed(good)
        # and on a Solo that had nothing
        self.setUp()
        D.SHARE = repack(broken)
        self.assertIn("taken off again", self.do("install")["text"])
        self.assertFalse(os.path.exists(APP))
        self.assertNotIn("SWU:", get(R + "/etc/inittab"))

    def test_file_that_is_not_valid_python(self):
        self.earlier()
        D.SHARE = repack(lambda f: f.update({"files/auth.py": b"def (\n"}))
        self.assertIn("auth.py does not run", self.do("install")["text"])
        self.assertTrue(os.path.exists(APP + "/old_module.py"))
        self.assertFalse(os.path.exists(APP + ".new"))

    def test_refused(self):
        self.earlier()
        before = sorted(os.listdir(R + "/log"))
        TELEM.armed = True
        time.sleep(0.5)
        self.assertIn("ARMED", self.do("install")["text"])
        self.assertIn("ARMED", self.do("remove")["text"])
        TELEM.armed = None
        time.sleep(0.5)
        self.assertIn("No telemetry", self.do("install")["text"])
        TELEM.armed = False
        put(R + "/VERSION", "3.0.0\n3dr-solo-x\n")
        self.assertIn("needs Open Solo 4.0.0 or later", self.do("install")["text"])
        D.SHARE = repack(lambda f: None)
        put(D.SHARE + "/solo-drone.md5", "0" * 32)
        put(R + "/VERSION", "4.0.0\n3dr-solo-x\n")
        self.assertIn("damaged", self.do("install")["text"])
        self.assertEqual(sorted(os.listdir(R + "/log")), before)
        self.down = time.time() + 99
        self.assertIn("did not answer", self.do("install")["text"])
        self.assertEqual(D.status()["reached"], False)

    def test_busy_solo(self):
        self.do("install")
        page_py = APP + "/solo_web_app.py"
        text = get(page_py)
        self.assertIn('{"busy": null}', page("/api/busy"))
        put(page_py, text.replace("    if flash_mgr.flash_engine.is_flashing:\n        return", "    if True:\n        return", 1))
        os.kill(INIT.p.pid, signal.SIGTERM)
        time.sleep(5)
        self.assertEqual(self.do("install")["text"], "On the Solo: Firmware flashing is in progress. Wait until it has finished")
        self.assertEqual(self.do("remove")["text"], "On the Solo: Firmware flashing is in progress. Wait until it has finished")
        self.assertTrue(os.path.exists(page_py))

    def test_link_drops_while_the_solo_works(self):
        real = D.start

        def start(script, job):
            real(script, job)
            self.down = time.time() + 12
        D.start = start
        try:
            self.assertTrue(self.do("install")["ok"])
        finally:
            D.start = real
        self.installed()

    def test_one_job_at_a_time(self):
        D.tell("install", "Working on the Solo")
        sys.argv = ["drone_pkg.py", "remove"]
        self.assertEqual(D.main(), 1)
        self.assertEqual(self.cmds, [])
        D.tell("install", D.STARTING)                 # as the page's server writes it: not a job yet
        self.assertTrue(D.state()["busy"])


if __name__ == "__main__":
    if os.geteuid() or [n for _, n in socket.if_nameindex() if n not in ("lo", "tunl0", "sit0")]:
        sys.exit("run it as root in a network of its own (see the top of this file)")
    INIT.start()
    TELEM.start()
    try:
        unittest.main()
    finally:
        INIT.off = True
        time.sleep(1)
        shutil.rmtree(T, ignore_errors=True)