#!/usr/bin/env python3
"""A Solo with 3DR's own software gets Open Solo from the controller: drone_pkg.py opensolo + package/solo-os/update.sh.

    sudo unshare -n sh -c "ip link set lo up; python3 scripts/host/test-solo-os.py STOCK_ROOT STOCK_INIT NEW_ROOT"

STOCK_ROOT   3DR's 2.4.2 system, unpacked (its squashfs)
STOCK_INIT   the start script inside its kernel, which holds 3DR's updater: its update part is run here as it is,
             with the paths and the disk commands pointed at a folder
NEW_ROOT     our Open Solo image, unpacked
Linux, root, cut off from every network. Needs build/out/solo-os (make-solo-os.py).
A folder stands in for the Solo; the Utility on the new system is only acted out (its Cube update and the drone package).
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..", "..")
STOCK, INIT, NEW = sys.argv[1:4]
T = tempfile.mkdtemp(prefix="solo-os-")
R = T + "/solo"
os.environ.update(SOLO_DRONE_ROOT=R, SOLO_OS_ROOT=R, SOLO_OS_REBOOT="echo x >> %s/reboots" % T, PYTHONDONTWRITEBYTECODE="1")
os.environ["PATH"] = T + "/bin:" + os.environ["PATH"]
sys.path.insert(0, os.path.join(REPO, "target-root/opt/solo-openipc/bin"))
sys.path.insert(0, os.path.join(REPO, "target-root/opt/solo-openipc/web"))
stub = types.ModuleType("settings_server")
stub.read_conf, stub.write_conf, stub.validate = dict, (lambda c: None), (lambda d: d)
sys.modules["settings_server"] = stub
import drone_pkg as D                                               # noqa: E402
import solo_holds as H                                              # noqa: E402

D.OS_DIR = os.path.join(REPO, "build/out/solo-os")
D.STATE = T + "/state.json"
D.POLL_S = 0.3
WPA = open(STOCK + "/etc/wpa_supplicant.orig").read() + '\nnetwork={\n\tssid="SoloLink_TEST"\n\tpsk="secret12"\n}\n'
sh = lambda cmd: subprocess.run(["sh", "-c", cmd], capture_output=True, text=True)


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def updater():
    """3DR's own update part of the start script, for the folder."""
    s = open(INIT).read()
    s = s[s.index("    if [ -e /mnt/log/updates/UPDATE ]; then"):s.index("    elif [ -e /mnt/log/updates/FACTORYRESET ]; then")] + "    fi\n"
    for a, b in (("/sbin/shutdown -r -n now", "exit 0"), ("mkfs.vfat /dev/mmcblk0p2 -n LATEST", "rm -rf %s/p2; mkdir %s/p2" % (T, T)),
                 ("mkdir /mnt/latest", ":"), ("mount /dev/mmcblk0p2 /mnt/latest", ":"), ("setScreenUpdating", ":"), ("setLedUpdating", ":"),
                 ("setLedDone", ":"), ("of=/dev/mmcblk0 bs=512 seek=2", "of=%s/uboot" % T), ("cd ~/", "cd /")):
        assert a in s, a
        s = s.replace(a, b)
    s = s.replace("/mnt/latest", T + "/p2").replace("/mnt/log", R + "/log")
    assert not re.search(r"/dev/mmc|parted -s.*rm [12]", s.split("RESETSETTINGS")[0]), s
    put(T + "/updater.sh", s.replace("[ $md5res == 'OK' ]", "[ $md5res = 'OK' ]"))       # BusyBox sh knows ==, dash doesn't


class Box(threading.Thread):
    """The Solo's power: on a restart the updater runs, then what the new system does by itself."""
    def __init__(self):
        threading.Thread.__init__(self, daemon=True)
        self.seen, self.off, self.cube, self.before = 0, False, "ok", None

    def run(self):
        while True:
            n = len(open(T + "/reboots").read().split()) if os.path.exists(T + "/reboots") else 0
            if n > self.seen:
                self.seen, self.off = n, True
                self.overlay = sorted(os.path.relpath(os.path.join(d, f), R + "/mnt/rootfs.rw") for d, _, fs in os.walk(R + "/mnt/rootfs.rw") for f in fs)
                if self.before:
                    self.before()
                r = sh("sh %s/updater.sh" % T)
                self.said = r.stdout + r.stderr
                if os.path.exists(T + "/p2/uImage"):
                    shutil.copyfile(NEW + "/VERSION", R + "/VERSION")
                    put(R + "/usr/bin/SoloWebUtility2/version.json", open(NEW + "/usr/bin/SoloWebUtility2/version.json").read())
                time.sleep(1)
                self.off = False
                if os.path.exists(T + "/p2/uImage") and self.cube == "ok":
                    time.sleep(1.5)
                    self.parked = open(R + "/log/firmware/pending_cube/pending.json").read()
                    shutil.rmtree(R + "/log/firmware/pending_cube")
                elif self.cube == "failed":
                    p = R + "/log/firmware/pending_cube/pending.json"
                    d = __import__("json").load(open(p))
                    d.update(gave_up=True, tries=3)
                    put(p, __import__("json").dumps(d, indent=2, sort_keys=True))
            time.sleep(0.1)


class NewSolo(unittest.TestCase):
    def setUp(self):
        for p in (R, T + "/p2"):
            shutil.rmtree(p, ignore_errors=True)
        for p in (T + "/reboots", D.STATE):
            if os.path.exists(p):
                os.remove(p)
        shutil.copytree(D.OS_DIR, T + "/osdir", dirs_exist_ok=True)
        put(R + "/VERSION", open(STOCK + "/VERSION").read())
        put(R + "/proc/mounts", "/dev/mmcblk0p3 %s/mnt/rootfs.rw ext3 rw 0 0\n/dev/mmcblk0p4 %s/log ext3 rw 0 0\n" % (R, R))
        put(R + "/proc/partitions", "major minor  #blocks  name\n\n 179        2      98304 mmcblk0p2\n")
        for n in ("conf", "base", "conf.md5", "base.md5", "orig.md5"):
            put(R + "/mnt/rootfs.rw/etc/wpa_supplicant." + n, WPA if n == "conf" else "x")
        for n in ("etc/inittab", "etc/ssh/key", "PIX_VERSION", ".hidden", "firmware/old.px4", "usr/bin/mine"):
            put(R + "/mnt/rootfs.rw/" + n, "old")
        put(R + "/log/updates/other.tar.gz", "junk")
        put(R + "/log/mine.txt", "kept")
        BOX.seen, BOX.off, BOX.cube, BOX.before, self.installed = 0, False, "ok", None, []
        self.armed, self.battery = False, 80
        updater()
        put(T + "/bin/runlevel", "#!/bin/sh\necho 3 4\n")
        os.chmod(T + "/bin/runlevel", 0o755)

        def args(cmd):
            if BOX.off:
                raise H.SoloError("Solo not answering")
            return ["sh", "-c", cmd], dict(os.environ)
        H.ssh_args = args

        def armed(secs=5, info=None):
            if info is not None:
                info["battery"] = self.battery
            return None if BOX.off else self.armed
        D.armed = armed
        self.real = D.work
        D.work = lambda action, shown=None: self.installed.append((action, shown)) or "Installed: X"

    def tearDown(self):
        D.work = self.real

    def go(self, cube="CubeSolo"):
        sys.argv = ["drone_pkg.py", "opensolo", cube]
        D.main()
        return D.state()

    def untouched(self):
        self.assertEqual(open(R + "/VERSION").read(), open(STOCK + "/VERSION").read())
        self.assertTrue(os.path.exists(R + "/mnt/rootfs.rw/etc/ssh/key"))
        self.assertFalse(os.path.exists(T + "/reboots") or os.path.exists(R + "/log/updates/UPDATE"))

    def test_new_solo(self):
        self.assertEqual(D.status()["os"], "2.4.2")
        s = self.go()
        self.assertEqual((s["ok"], s["text"]), (True, "Open Solo 4.0.0 is on the Solo. Installed: X. Calibrate before you fly"))
        self.assertEqual(self.installed, [("install", "opensolo")])
        self.assertIn("Done updating", BOX.said)
        # the system partition holds exactly the image, and the factory one was never named
        for n in ("uImage", "imx6solo-3dr-1080p.dtb", "u-boot.imx"):
            self.assertTrue(os.path.getsize(T + "/p2/" + n) > 30000)
        sq = T + "/p2/3dr-solo-imx6solo-3dr-1080p.squashfs"
        with tarfile.open(D.OS_DIR + "/3dr-solo.tar.gz") as t:
            self.assertEqual(os.path.getsize(sq), [m.size for m in t.getmembers() if m.name.endswith("squashfs")][0])
        self.assertEqual(BOX.overlay, sorted("etc/wpa_supplicant." + n for n in ("conf", "base", "conf.md5", "base.md5", "orig.md5")))
        self.assertEqual(open(R + "/mnt/rootfs.rw/etc/wpa_supplicant.conf").read(), WPA)
        self.assertEqual(open(R + "/log/mine.txt").read(), "kept")
        self.assertFalse(os.path.exists(R + "/log/solo-os") or os.path.exists(R + "/log/updates/UPDATE"))
        # the waiting Cube update is one the Utility in the image accepts
        self.assertIn('"stage": "parked"', BOX.parked)
        self.assertIn("arducopter_CubeSolo_4.7.3.apj", BOX.parked)

    def test_the_utility_takes_the_waiting_cube_update(self):
        BOX.cube = "leave"
        D.CUBE_S, old = 2, D.CUBE_S
        try:
            s = self.go("CubeGreen")
        finally:
            D.CUBE_S = old
        self.assertIn("the Cube's update has not finished", s["text"])
        code = ("import sys; sys.path.insert(0, %r); import flash_mgr as f; f.PENDING_CUBE_APJ=%r; f.PENDING_CUBE_INFO=%r; "
                "i = f.read_pending_cube_flash(); print(i['cube_type'], i['stage'], i['tries'], f._get_file_md5(f.PENDING_CUBE_APJ) == i['md5'])"
                % (NEW + "/usr/bin/SoloWebUtility2", R + "/log/firmware/pending_cube/arducopter.apj", R + "/log/firmware/pending_cube/pending.json"))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(r.stdout.strip().splitlines()[-1:], ["CubeGreen parked 0 True"], r.stderr)

    def test_the_cube_refuses(self):
        BOX.cube = "failed"
        s = self.go()
        self.assertEqual((s["ok"], self.installed), (False, [("install", "opensolo")]))
        self.assertIn("Use Cube Only", s["text"])

    def test_image_spoilt_before_the_restart(self):
        def spoil():
            with open(R + "/log/updates/3dr-solo.tar.gz", "r+b") as f:
                f.seek(5000000)
                f.write(b"spoilt")
        BOX.before = spoil
        s = self.go()
        self.assertIn("did not take the new system (MD5 Failed). It still has version 2.4.2", s["text"])
        self.assertFalse(os.path.exists(T + "/p2/uImage"))

    def test_nothing_changed_when_refused(self):
        self.armed = True
        self.assertIn("ARMED", self.go()["text"])
        self.armed, self.battery = False, 25
        self.assertIn("battery is at 25 %", self.go()["text"])
        self.battery = 80
        self.assertIn("Which Cube", self.go("CubeBlue")["text"])
        put(R + "/proc/partitions", " 179        2      40000 mmcblk0p2\n")
        self.assertIn("too small", self.go()["text"])
        put(R + "/proc/mounts", "/dev/mmcblk0p3 %s/log ext3 rw 0 0\n" % R)
        self.assertIn("not laid out", self.go()["text"])
        put(R + "/VERSION", "2.4.2\n3dr-controller-imx6solo-3dr-artoo-2016\n")
        self.assertIn("not a Solo", self.go()["text"])
        for v in ("4.0.0", "4.1.0"):                       # never an older Open Solo over a newer one
            put(R + "/VERSION", v + "\n3dr-solo-x\n")
            self.assertIn("has Open Solo %s already" % v, self.go()["text"])
        put(R + "/VERSION", open(STOCK + "/VERSION").read())
        self.untouched()

    def test_from_the_box_no_telemetry(self):
        self.armed = None                                  # 0.6 with a newer controller
        self.assertIn("No telemetry", self.go()["text"])
        self.untouched()
        put(T + "/bin/runlevel", "#!/bin/sh\necho N 3\n")
        self.assertIn("is on the Solo. Installed: X", self.slow()["text"])

    def slow(self):
        """The telemetry comes with the new system."""
        a, D.armed = D.armed, lambda secs=5, info=None: False if BOX.seen else None
        try:
            return self.go()
        finally:
            D.armed = a

    def test_battery_not_told(self):
        self.battery = -1                                  # a bench supply
        self.assertTrue(self.go()["ok"])

    def test_copy_cut_off(self):
        real = H.ssh_args
        H.ssh_args = lambda cmd: (["sh", "-c", "head -c 3000000 | " + cmd.replace("cat >", "cat >", 1)], real(cmd)[1]) if "3dr-solo.tar.gz" in cmd and "cat >" in cmd else real(cmd)
        self.assertIn("did not arrive whole", self.go()["text"])
        self.untouched()

    def test_files_not_on_the_controller(self):
        old, D.OS_DIR = D.OS_DIR, T + "/none"
        try:
            self.assertEqual(D.status()["opensolo"], "")
            self.assertIn("not on this controller", self.go()["text"])
        finally:
            D.OS_DIR = old
        self.untouched()


if __name__ == "__main__":
    if os.geteuid() or [n for _, n in socket.if_nameindex() if n not in ("lo", "tunl0", "sit0")]:
        sys.exit("run it as root in a network of its own (see the top of this file)")
    BOX = Box()
    BOX.start()
    try:
        unittest.main(argv=sys.argv[:1], warnings="ignore")
    finally:
        shutil.rmtree(T, ignore_errors=True)