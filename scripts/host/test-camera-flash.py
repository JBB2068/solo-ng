#!/usr/bin/env python3
# test-camera-flash.py   (PC, run from the repo root; contacts nothing)
# The controller's over-the-air camera update (bin/camera_flash.py) with a pretend camera: the right
# firmware for each camera, and nothing written when anything doesn't fit.
import hashlib
import io
import os
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, "target-root/opt/solo-openipc/bin")
import camera_flash as cf
import camera_fw as fw

GEN30, GEN38, RC = "openipc.ssc30kq-nor-wfbng.tgz", "openipc.ssc338q-nor-wfbng.tgz", "ssc338q_wfbng_runcam-wifilink-nor.tgz"


def archive(path, chip, damaged=False):
    with tarfile.open(path, "w:gz") as t:
        for n in fw.images(chip):
            data = (path + n).encode() * 50
            for name, d in ((n, data), (n + ".md5sum", (hashlib.md5(data).hexdigest() + "  " + n + "\n").encode())):
                if damaged and name == n:
                    d = d[:-1] + b"?"
                ti = tarfile.TarInfo(name)
                ti.size = len(d)
                t.addfile(ti, io.BytesIO(d))


class Cam(object):
    def __init__(self, soc="ssc30kq", platform="ssc30kq_wfbng", mtd="5", free="40000", there=True, refuses=False,
                 back=True, drop=False, arm_at=None, settings=False):
        self.__dict__.update(locals())
        self.files, self.wrote, self.boot, self.now, self.screen, self.arm = {}, None, "b1", 0.0, [], arm_at == "start"

    def time(self): return self.now
    def sleep(self, s): self.now += s
    def show(self, title, lines, short=""): self.screen.append(" ".join([title] + lines))

    def ssh(self, cmd, stdin_file=None, timeout=20):
        self.now += 1
        if not self.there:
            return False, "timeout"
        if cmd == cf.ASK:
            return True, "UP\nSOC=%s\n%sBOOT=%s\nFREE=%s\nMTD=%s\n" % (
                self.soc, "PLATFORM=%s\n" % self.platform if self.platform else "", self.boot, self.free, self.mtd)
        if cmd.startswith("cat > "):
            d = open(stdin_file, "rb").read()
            self.files[cmd[6:]] = d[:10] if self.drop else d
            if self.arm_at == "copy":
                self.arm = True
            return not self.drop, ""
        if cmd.startswith("md5sum < "):
            return True, hashlib.md5(self.files[cmd[9:]]).hexdigest() + "  -"
        if "sysupgrade" in cmd:
            assert " -z " in cmd and " -n" not in cmd, "keeps the settings, stays offline"
            if not self.refuses:
                self.wrote, self.boot, self.there = cmd, "b2", self.back
            return True, "started"
        if "su.log" in cmd:
            return True, "Stop services\nNo room. Aborting."
        return True, "2.6.11.15\n\ndbclient: Caution, skipping hostkey check"


def check(name, cam, want, wrote=None, have=(GEN30, GEN38, RC), damaged=False):
    d = tempfile.mkdtemp()
    for n in have:
        archive(os.path.join(d, n), fw.chip_of(n), damaged)
    fw.DIR, cf.DBM, cf.KEY, cf.PENDING_FLAG = d, d, d, os.path.join(d, "flag")
    cf.RUN_FILE, cf.Screen = os.path.join(d, "run"), lambda: None
    cf.SU_FILE = os.path.join(d, "su")
    cf.run_ssh, cf.show, cf.clear_screen, cf.armed = cam.ssh, cam.show, lambda: None, lambda: cam.arm
    cf.time = type("T", (), {"time": staticmethod(cam.time), "sleep": staticmethod(cam.sleep), "strftime": staticmethod(lambda f: "")})
    cf.log = lambda m: None
    cf.SETTINGS_FLAG, ran = os.path.join(d, "settings" if not cam.settings else "flag2"), []
    open(os.path.join(d, "flag2"), "w").close()
    cf.subprocess = type("S", (), {"call": staticmethod(lambda a: ran.append((a[-1], cam.now)))})
    rc = cf.main()
    bad = []
    if want not in cam.screen[-1]:
        bad.append("screen: " + cam.screen[-1])
    if bool(cam.wrote) != bool(wrote) or (rc == 0) != (want == "updated"):
        bad.append("wrote: %s, result %s" % (cam.wrote, rc))
    if os.path.exists(cf.RUN_FILE):
        bad.append("still marked as running")
    if rc == 0 and not cam.screen[-1].endswith("OpenIPC 2.6.11.15"):
        bad.append("screen: " + cam.screen[-1])
    if cam.refuses and (cam.now > 90 or "No room" not in open(cf.SU_FILE).read()):
        bad.append("refusal not noticed at once, or its reason not kept")
    if [a for a, _ in ran] != (["off"] if cam.settings else []):
        bad.append("settings mode: %s" % ran)
    if wrote and cam.wrote:
        sent = cam.files["/tmp/fw/" + fw.images(fw.chip_of(wrote))[0]]
        if not sent.startswith(os.path.join(d, wrote).encode()):
            bad.append("another archive was sent")
    print("%-62s %s" % (name, "ok" if not bad else "FAILED  " + "; ".join(bad)))
    return not bad


r = [
    check("Sphere Link", Cam(), "updated", GEN30),
    check("started in Settings mode: radio on first", Cam(settings=True), "updated", GEN30),
    check("ssc338q, generic build", Cam("ssc338q", "ssc338q_wfbng"), "updated", GEN38),
    check("RunCam WiFiLink 2, its board build", Cam("ssc338q", "ssc338q_wfbng_runcam-wifilink"), "updated", RC),
    check("older firmware without a board name", Cam("ssc338q", ""), "updated", GEN38),
    check("RunCam, only Sphere Link firmware here: nothing written", Cam("ssc338q", "ssc338q_wfbng"), "No firmware for this camera",
          have=(GEN30,)),
    check("RunCam board build, only the generic one here", Cam("ssc338q", "ssc338q_wfbng_runcam-wifilink"),
          "No firmware for this camera", have=(GEN30, GEN38)),
    check("only says ssc33x: nothing written", Cam("ssc33x", ""), "Not a camera I know"),
    check("chip and firmware don't agree", Cam("ssc338q", "ssc30kq_wfbng"), "Not a camera I know"),
    check("no chip given", Cam("", "ssc30kq_wfbng"), "Not a camera I know"),
    check("other flash layout", Cam(mtd="4"), "Not a camera I know"),
    check("damaged archive", Cam(), "Firmware file is bad", damaged=True),
    check("no room", Cam(free="100"), "Camera has no room"),
    check("camera not there", Cam(there=False), "Camera not answering"),
    check("link drops during the copy", Cam(drop=True), "Copy failed"),
    check("armed at the start", Cam(arm_at="start"), "ARMED"),
    check("armed during the copy", Cam(arm_at="copy"), "ARMED"),
    check("camera refuses: not called updated", Cam(refuses=True), "Camera refused update"),
    check("camera doesn't come back", Cam(back=False), "No answer after update", GEN30),
]
# The page really reaches the screen, and again before the firmware drops it.
import socket
import time
from importlib import reload
cf = reload(cf)
rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
rx.bind(("127.0.0.1", 0))
rx.settimeout(6)
cf.screen_page.supported = lambda: True
Page = cf.screen_page.Page


class To(Page):
    def __init__(self):
        Page.__init__(self, rx.getsockname()[1])

    def show(self, title, lines):                # Python 2 sends the text as it is
        self.udp.sendto(("\x03" + cf.screen_page.build(title, lines)).encode(), self.addr)

    def clear(self): self.udp.sendto(b"\x04", self.addr)


cf.screen_page.Page = To
d = tempfile.mkdtemp()
cf.SHOT_FILE, cf.STATUS_FILE, cf.LOG_FILE = [os.path.join(d, n) for n in ("shot", "status", "log")]
cf.screen = cf.Screen()
cf.show("Camera Update|upload", ["Sending"], "CAM: UPLOAD")
got = [rx.recv(300), rx.recv(300)]
cf.clear_screen()
time.sleep(.1)
while got[-1][:1] == b"\x03":
    got.append(rx.recv(300))
r.append(got[0] == got[1] == b"\x03Camera Update|upload\nSending" and got[-1] == b"\x04" and not os.path.exists(cf.SHOT_FILE))
print("%-62s %s" % ("on the screen, sent again, cleared", "ok" if r[-1] else "FAILED %r" % got))
for n, want in (("../x.tgz", None), ("openipc.ssc30kq-nor-wfbng.tgz", "ssc30kq"), (RC, "ssc338q"), ("openipc.hi3516-nor-wfbng.tgz", None)):
    r.append(fw.chip_of(n) == want)
print("PASS" if all(r) else "FAIL")
sys.exit(not all(r))
