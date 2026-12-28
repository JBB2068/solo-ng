#!/usr/bin/env python3
# test-installer.py   (PC, run from the repo root; contacts no real device)
# Part 1: installer/engine.py against a pretend controller and Solo, with a pretend clock.
# Part 2: installer/link.py against a small SSH server on this PC (login, commands, copying).
import base64
import hashlib
import os
import re
import types
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, "installer")
import camera
import engine
import link
from engine import LinkError, Setup, Stop

BUILD = {"controller": "3dr-controller-x", "solo": "3dr-solo-x"}
MODEQ = "What do you want to use this controller for?"


class World(object):
    """The two devices, the clock and the owner."""
    def __init__(self, ctrl="4.0.0", solo="4.0.0", answers=(), **k):
        self.t = 0
        self.v = {"controller": ctrl, "solo": solo}
        self.pix, self.board, self.armed = "4.7.3", "black", "0"
        self.stm = None               # /STM_VERSION; None: the one that comes with the controller's Open Solo
        self.card5, self.pending, self.pair_at, self.joined = False, 0, None, True
        self.flash_rc, self.arrives, self.bad_md5, self.drop = 0, None, 0, None
        self.no_ng = self.old_ng = False
        self.utility = True
        self.last_boot, self.slow = "solo", 70
        self.no_return, self.flash_log, self.flash_at = False, [], None
        self.__dict__.update(k)
        self.down, self.back, self.mark, self.files, self.ran = {}, {}, set(), {}, []
        self.asked, self.notices, self.answers = [], [], dict(answers)
        self.answers.setdefault(MODEQ, "solo")
        self.answers.setdefault(FLASHQ, "flash")
        self.texts = {}
        self.mode_asked = None        # how many things had happened on the devices when it was asked
        self.steps, self.busy_on, self.new_cube = [], False, False

    # clock
    def clock(self): return self.t
    def sleep(self, s): self.t += s

    # window
    def step(self, n): self.steps.append(n)
    def say(self, s): pass
    def log(self, s): pass
    def progress(self, a, b): pass
    def notice(self, s):
        if s:
            self.notices.append(s)
            if self.pair_at == "asked":
                self.down["solo"] = self.t + 60
    def busy(self, on): self.busy_on = on
    def ask(self, title, text, buttons):
        if title == MODEQ:
            self.mode_asked = len(self.ran) + self.t
            return self.answers.get(title)
        self.asked.append(title)
        self.texts[title] = text
        a = self.answers.get(title)
        return a.pop(0) if isinstance(a, list) else a

    def ask_password(self, title, text):
        self.asked.append(title)
        a = self.answers.get(title)
        return a.pop(0) if isinstance(a, list) else a

    def terminal(self, title, text, term):
        a = self.ask(title, text, ())
        self.cam.owner = a == "claimed"
        return a

    # connection
    def up(self, dev):
        self.t += 1
        if not self.joined or not self.v[dev]:
            return bool(dev == "solo" and self.arrives and self.t > self.arrives and self.v.__setitem__("solo", "4.0.0") is None)
        return self.t >= self.down.get(dev, 0)
    def join(self, ssid, factory=False): return False if not self.joined else self.up("controller")
    def password(self, dev): return "pw"
    def login(self, dev, ask=True):
        if not self.up(dev):
            raise LinkError("down")
    def get(self, dev, path): return b"k" * 64

    def put(self, dev, src, dst, progress=None):
        assert self.up(dev), "copy to a device that is off"
        data = src if isinstance(src, bytes) else Path(src).read_bytes()
        self.files[dev, dst] = data if not self.bad_md5 else b"broken"
        self.bad_md5 = max(0, self.bad_md5 - 1)

    def deploy(self, pw):
        self.ran.append("deploy")
        self.files["solo", "/log/firmware/3dr-solo.tar.gz"] = b"solo image"
        self.files["solo", "/log/firmware/3dr-controller.tar.gz"] = b"" if self.drop == "deploy" else b"ctrl image"

    def update(self, dev, minutes):
        self.ran.append("update " + dev)
        self.down[dev] = 1e9 if self.no_return else self.t + minutes * 60
        self.v[dev] = "4.0.0"
        self.mark.discard(dev)

    def run(self, dev, cmd, timeout=120, tell=None):
        if not self.up(dev):
            raise LinkError("down")
        m = re.search(r"md5sum < (\S+)", cmd)
        if m:
            return 0, hashlib.md5(self.files.get((dev, m.group(1)), b"")).hexdigest() + "  -\n"
        if cmd == "cat /VERSION":
            return 0, "%s\n%s\n" % (self.v[dev], BUILD[dev])
        if "echo OLD" in cmd:
            return 0, ("OLD\n" if dev in self.mark else "") + self.v[dev] + "\n"
        if cmd.startswith("touch /home/root/.solo-ng-setup"):
            self.mark.add(dev)
        elif "cube-info.py" in cmd:
            return 0, "VER=%s\nARMED=%s\nBOARD=%s\n" % (self.pix, self.armed, self.board)
        elif "STM_VERSION" in cmd:
            if self.stm == "writing":
                self.stm = self.t + 120
            if isinstance(self.stm, str):
                return 0, self.stm + "\n" if self.stm else ""
            if self.stm and self.t <= self.stm:
                return 0, "0.6.14\n"
            v = self.v["controller"]          # as on real controllers: "OpenSolo-4.0.0", but "4.1.0"
            return 0, ("OpenSolo-" if v == "4.0.0" else "") + v + "\n"
        elif "pending.json" in cmd:
            self.pending = max(0, self.pending - 1) if self.pending != "gave_up" else self.pending
            return 0, '"gave_up": true' if self.pending == "gave_up" else "WAITING\n" if self.pending else "CLEAR\n"
        elif cmd.startswith("df -k /log"):
            return 0, "6000000\n"
        elif "hostapd.conf" in cmd:
            return 0, "SoloLink_PRETEND\n"
        elif "id_rsa.pub" in cmd:
            return 0, "ssh-rsa AAAAB3== solo\n"
        elif "authorized_keys" in cmd:
            self.ran.append("solo's key on the controller")
        elif "full-install.py" in cmd:
            self.ran.append("full install " + re.search(r"install\.py (\w+)", cmd).group(1))
            assert "nohup" in cmd and cmd.endswith("&"), "must survive a lost connection"
            self.flash_log = ["[I] start", "PROGRESS 50 half way"]
            self.flash_at = self.t + 40
            if self.drop == "wifi":               # the PC loses its Wi-Fi for 5 minutes
                self.down["solo"] = self.down["controller"] = self.t + 300
        elif "full-install.log" in cmd:
            if self.flash_at and self.t >= self.flash_at:
                self.flash_at = None
                if self.flash_rc:
                    self.flash_log.append("FAILED no battery")
                else:
                    self.update("controller", 6)
                    self.update("solo", 8)
                    if self.drop == "end":
                        raise LinkError("connection lost")
                    self.flash_log.append("FULL INSTALL STARTED")
            if cmd.startswith("grep"):
                return 0, "".join(l + "\n" for l in self.flash_log if l.startswith("FAILED"))
            return 0, "".join(l + "\n" for l in self.flash_log[int(re.search(r"\+(\d+)", cmd).group(1)) - 1:]) + "half a li"
        elif "drone_pkg.py install" in cmd:
            self.ran.append("newest utility")
            return (0, "x: Installed: X\n") if self.utility else (1, "x: No telemetry\n")
        elif "update-opensolo.sh prepare" in cmd:
            return 0, "ready\n"
        elif "update-opensolo.sh start" in cmd:
            self.update("controller", 6)
            if self.v["solo"]:
                self.down["solo"] = 1e9       # not paired any more
            return 0, "UPDATE STARTED\n"
        elif "MHz [161]" in cmd:
            return (0, "x") if self.card5 else (1, "")
        elif "uninstall-air.sh" in cmd and "echo old" in cmd:
            return 0, "old\n"                 # an older Solo-NG part is on the Solo
        elif "uninstall-air.sh" in cmd:
            self.ran.append("tidy " + dev)
        elif "install.sh" in cmd:
            assert engine.new_enough(self.v[dev]), "package on the old system"
            self.ran.append("package %s %s" % (dev, cmd.split("install.sh ")[1]))
        elif "reboot" in cmd:
            self.ran.append("restart " + dev)
            self.down[dev] = self.t + self.slow
        elif "boot.done" in cmd:
            return 0, ""
        elif "/bin/camera.py ]" in cmd:
            return 1 if self.no_ng else 0, ""
        elif "cat /opt/solo-openipc/etc/last-boot" in cmd:
            self.ran.append("last-boot solo")
            return 0, self.last_boot + "\n"
        elif "echo camera > /opt/solo-openipc/etc/last-boot" in cmd:
            self.ran.append("last-boot camera")
        elif "camera.make_key()" in cmd:
            if self.old_ng:
                return 1, "AttributeError: make_key"
            assert tell, "the radio key must not go to the log"
            self.ran.append("camera settings from the controller")
            return 0, ("KEY=ssh-ed25519 AAAAC3Nza solo-ng-controller\nDRONE=%s\nBANDWIDTH=HT20\nCAMERA_CHANNEL=149\n"
                       "LINK_ID=7669206\n" % base64.b64encode(DRONE).decode())
        return 0, ""


DRONE = bytes(range(64))
CLAIMQ = "Finish the camera's first start"
CAMQ, CONNECT, FLASHQ = engine.CAMQ, "Connect the camera", "Flash this camera?"


class Cam(object):
    """A pretend OpenIPC camera on the owner's network (installer/camera.py)."""
    def __init__(self, w, fw=True, later=False, there=True, takes=True, back=True, chip="ssc30kq", other=False, sensor="imx335", claim=None, build="apfpv-greg"):
        # claim: "after" flashing or "now", the camera waits for its owner to choose a password
        self.sensor, self.claim, self.build, self.unclaimed, self.owner = sensor, claim, build, [], False
        w.cam = self
        self.w, self.fw, self.later, self.there, self.takes, self.back = w, fw, later, there, takes, back
        self.chip, self.flashed, self.files, self.home_now = chip, False, {}, False
        self.others = [("192.168.1.70", "hi3516ev300")] if other else []

    def fetch_all(self):
        self.w.ran.append("download all")
        return {c: self.fetch(c) for c, _ in engine.CHIPS} if self.fw else {}

    def fetch(self, chip):
        if not self.fw and not (self.later and self.home_now):
            return None
        self.w.ran.append("firmware " + chip)
        return {"uImage." + chip: b"k" * 10, "rootfs.squashfs." + chip: b"r" * 10}

    def home(self):
        self.home_now = True
        self.w.ran.append("home network")
    def find(self, fresh=False):
        self.unclaimed = []
        if not self.owner and (self.claim == "now" or self.claim == "after" and self.flashed):
            self.unclaimed = ["192.168.1.60" if self.flashed else "192.168.1.50"]
            return []
        if fresh or self.flashed:
            return [("192.168.1.60", self.chip)] if self.flashed and self.back else []
        return [("192.168.1.50", self.chip)] if self.there else []
    def use(self, ip, fresh=False): self.w.ran.append("camera " + ip)
    def open_terminal(self, ip):
        self.w.ran.append("terminal " + ip)
        return types.SimpleNamespace(ip=ip, close=lambda all=True: self.w.ran.append("terminal closed, login " + ("too" if all else "kept")))
    def adopt(self, term):
        self.adopted = term.ip
        return self.chip
    def alive(self): return not self.flashed
    def close(self): pass
    def save(self, sub, name, data):
        self.w.ran.append("saved " + name)
        return "/backups/" + sub
    def put(self, data, dst): self.files[dst] = data

    def read(self, cmd):
        m = re.match(r"cat /dev/(mtd\d)", cmd)
        return m.group(1).encode() if m else b"sysupgrade: wrong image"

    def run(self, cmd, timeout=120):
        if "SENSOR=" in cmd:
            return 0, "SENSOR=%s\nVERSION=2.6.03.07\nBUILD=%s\n" % (self.sensor, self.build)
        m = re.match(r"md5sum < /dev/(mtd\d)", cmd)
        if m:
            return 0, hashlib.md5(m.group(1).encode()).hexdigest() + "  -\n"
        if "/proc/mtd" in cmd:
            return 0, "dev:    size   erasesize  name\nmtd0: 00050000 boot\nmtd1: 00200000 kernel\nTMPFREE=40000\n"
        if "sysupgrade" in cmd:
            assert self.files["/tmp/fw/uImage." + self.chip] == b"k" * 10, "kernel not copied"
            assert "--kernel=/tmp/fw/uImage.%s " % self.chip in cmd, "the camera's chip"
            self.w.ran.append("sysupgrade " + ("ok" if self.takes else "refused"))
            self.flashed = self.takes
        elif "CAMERA SET UP" in cmd:
            assert self.files.get("/etc/drone.key") == DRONE, "the controller's drone.key"
            self.w.ran.append("camera set up ch%s" % re.search(r"wireless.channel (\d+)", cmd).group(1))
            return 0, "CAMERA SET UP\n"
        elif "reboot" in cmd:
            self.w.ran.append("camera restart")
        return 0, ""


def check(name, want, expect=(), absent=(), files=None, cam=None, order=(), pick=None, **k):
    """pick: the tick boxes (solo, openipc, camera) of the window, instead of the questions."""
    w = World(**k)
    c = Cam(w, **cam) if cam is not None else None
    mode, camera = engine.picked(*pick) if pick else (None, None)
    s = Setup(w, w, files, w.deploy, sleep=w.sleep, clock=w.clock, cam=c, mode=mode, camera=camera)
    try:
        got = " ".join(s.run())
    except Stop as e:
        got = "STOP " + str(e)
    log = " | ".join(w.ran + w.asked + w.notices + [w.texts.get(FLASHQ, '')])
    if c and s.cam_note:
        got += " camera " + s.cam_note
    bad = []
    if not got.startswith(want):
        bad.append("result: " + got)
    bad += ["missing: " + x for x in expect if x not in log]
    bad += ["should not be there: " + x for x in absent if x in log]
    pos = [log.find(x) for x in order]
    if -1 in pos or pos != sorted(pos):
        bad.append("not in this order: %s" % " < ".join(order))
    if w.busy_on:
        bad.append("window still locked")
    if w.mode_asked != (None if pick else 0):
        bad.append("the setup mode was asked although it was ticked" if pick else "the setup mode was not asked first")
    print("%-62s %s" % (name, "ok" if not bad else "FAILED"))
    for b in bad:
        print("    " + b)
    if bad:
        print("    " + log)
    return not bad


def part1():
    d = tempfile.mkdtemp()
    files = {"md5": {"3dr-solo.tar.gz": hashlib.md5(b"solo image").hexdigest(),
                     "3dr-controller.tar.gz": hashlib.md5(b"ctrl image").hexdigest()}}
    for n in ("controller.tar.gz", "cube-info.py", "full_install.py", "update-opensolo.sh", "3dr-controller.tar.gz"):
        files[n] = os.path.join(d, n)
        Path(files[n]).write_text(n)
    yes, black = ("Update to Open Solo 4?", "yes"), ("Which Cube is in the Solo?", "black")
    green, cam = ("Which Cube is in the Solo?", "green"), (MODEQ, "camera")
    asolo, both = (MODEQ, "solo"), (MODEQ, "both")
    up = ("deploy", "full install", "update")
    r = [
        check("both up to date: no questions", "solo solo", ["package controller --vehicle solo --set-vehicle", "tidy solo", "restart solo | restart controller"], up + ("?",), files),
        check("both on Open Solo 4.2.0: installed, never updated", "solo solo", ["package controller --vehicle solo --set-vehicle", "tidy solo"], up + ("?", "newest utility"), files,
              ctrl="4.2.0", solo="4.2.0"),
        check("both old, 3DR software: black Cube without asking", "solo", ["deploy | solo's key on the controller | full install solo", "Wait until the arm lights have stopped", "still change after 10 full minutes, switch the Solo off", "Pair button",
              "package controller", "tidy solo", "newest utility"], ["Which Cube"], files, ctrl="2.4.2", solo="2.4.2", pix="1.5.3", board="?", answers=[yes]),
        check("both new already: the Utility is left alone", "solo", (), ["newest utility"], files),
        check("newest Utility can't be put on: still done", "solo", ["newest utility"], (), files, solo="2.4.2", utility=False, answers=[yes]),
        check("old Solo, ArduCopter that gives its board: green", "solo", ["full install green"], ["Which Cube"], files, solo="3.0.0", board="green", answers=[yes]),
        check("old Solo, 3.5.7: asks, black", "solo", ["Which Cube", "full install solo"], (), files, solo="3.0.0", pix="3.5.7", board="?", answers=[yes, black]),
        check("old Solo, 3.5.7: asks, green", "solo", ["Which Cube", "full install green"], (), files, solo="3.0.0", pix="3.5.7", board="?", answers=[yes, green]),
        check("Cube question stopped: nothing changed", "STOP Nothing", ["Which Cube"], up + ("package",), files, solo="3.0.0", pix="3.5.7", board="?"),
        check("update not confirmed: nothing changed", "STOP Nothing", (), ("deploy", "full install", "package"), files, solo="2.4.2"),
        check("armed: stops", "STOP The Solo is ARMED", (), up + ("package",), files, armed="1"),
        check("controller alone, old, camera", "camera", ["update controller", "package controller --vehicle camera"], ["full install", "tidy solo"], files,
              ctrl="2.4.2", solo=None, card5=True, answers=[yes, cam]),
        check("camera, stock card: restarts and comes back", "camera", ["restart controller"], ["restart solo"], files, solo=None, answers=[cam]),
        check("old controller, new Solo: only the controller, pair again", "solo", ["update controller", "Pair button", "tidy solo"], ["full install", "arm lights"], files,
              ctrl="2.4.2", pair_at="asked", answers=[yes]),
        check("Solo switched on later", "solo", ["update controller", "tidy solo"], (), files, solo=None, arrives=200, ctrl="2.4.2", pair_at="asked", answers=[asolo, yes]),
        check("Solo never comes", "STOP The Solo did not connect", (), ("package",), files, solo=None, ctrl="2.4.2", answers=[asolo]),
        check("no controller", "STOP No controller", (), ("package",), files, joined=False),
        check("images not copied completely: old system stays", "STOP Copying Open Solo 4", ["deploy"], ["full install", "package"], files, solo="2.4.2", drop="deploy", answers=[yes]),
        check("Full Install refuses", "STOP The update did not start: no battery", (), ["package"], files, solo="2.4.2", flash_rc=1, answers=[yes]),
        check("connection lost as it restarts: looks at the result", "solo", ["tidy solo"], (), files, solo="2.4.2", drop="end", answers=[yes]),
        check("Full Install refuses while the PC has no Wi-Fi", "STOP The update did not start: no battery", (), ["package"], files, solo="2.4.2", flash_rc=1, drop="wifi", answers=[yes]),
        check("controller doesn't come back", "STOP The controller did not come back", (), ["package"], files, solo="2.4.2", no_return=True, answers=[yes]),
        check("waits for the screen firmware", "solo", ["package controller"], (), files, stm="writing"),
        check("both on Open Solo 4.1.0", "solo solo", ["package controller --vehicle solo --set-vehicle", "restart controller"], up + ("?",), files,
              ctrl="4.1.0", solo="4.1.0"),
        check("4.1.0, waits for the screen firmware", "solo", ["package controller"], up, files, ctrl="4.1.0", solo="4.1.0", stm="writing"),
        check("4.1.0 with Solo-NG's screen: setup run again", "solo", ["package controller"], up, files, ctrl="4.1.0", solo="4.1.0", stm="4.1.0-ng1"),
        check("4.0.0 with Solo-NG's screen: setup run again", "solo", ["package controller"], up, files, stm="4.0.0-ng4"),
        check("screen firmware stays old: stops, says which", "STOP The controller's screen firmware is not up to date yet (it reports 0.6.14)",
              (), ("package",), files, ctrl="4.1.0", solo="4.1.0", stm="0.6.14"),
        check("screen firmware reports nothing: stops, says so", "STOP The controller's screen firmware is not up to date yet (it reports nothing)",
              (), ("package",), files, ctrl="4.1.0", solo="4.1.0", stm=""),
        check("waits for the Cube after the first start", "solo", ["tidy solo"], (), files, solo="2.4.2", pending=20, answers=[yes]),
        check("Cube gave up: says so", "STOP The flight controller (Cube)", (), ["package"], files, pending="gave_up"),
        check("damaged copy: copied again", "solo", ["tidy solo"], (), files, bad_md5=2),
        check("copy always damaged: stops", "STOP Copying", (), ["package"], files, bad_md5=99),
        # the setup mode, asked before anything else
        check("mode question stopped: nothing changed", "STOP Nothing", (), ("package", "restart", "update"), files, answers=[(MODEQ, None)]),
        check("mode asked before looking for the controller", "STOP Nothing", (), ("package",), files, joined=False, answers=[(MODEQ, None)]),
        check("both, Solo there: asks at power-on", "both solo", ["package controller --vehicle ask --set-vehicle", "tidy solo", "restart solo"], ("No Solo",), files, answers=[both]),
        check("both, no Solo, go on without it", "both camera", ["No Solo is connected", "package controller --vehicle ask"], ("tidy solo", "restart solo"), files,
              solo=None, ctrl="2.4.2", answers=[both, yes, ("No Solo is connected", "camera")]),
        check("both, no Solo, waits for it", "both solo", ["No Solo is connected", "tidy solo"], (), files,
              solo=None, arrives=200, ctrl="2.4.2", pair_at="asked", answers=[both, yes, ("No Solo is connected", "solo")]),
        check("OpenIPC only: an old Solo is left alone", "camera camera", ["package controller --vehicle camera --set-vehicle"],
              ("full install", "deploy", "tidy solo", "restart solo", "Which Cube", "Update"), files, solo="2.4.2", card5=True, answers=[cam]),
        check("Solo only, no Solo: waits, no camera choice", "STOP The Solo did not connect", (), ("package", "No Solo is connected"), files, solo=None, ctrl="2.4.2"),
        # the controller has Open Solo 4: the Solo does not have to be there
        check("Solo only, new controller, no Solo: goes on", "solo camera", ["package controller --vehicle solo", "restart controller"],
              ("tidy solo", "restart solo", "No Solo is connected", "Pair button"), files, solo=None),
        check("both, new controller, no Solo: goes on", "both camera", ["package controller --vehicle ask", "restart controller"],
              ("tidy solo", "restart solo", "No Solo is connected", "Pair button"), files, solo=None, answers=[both]),
        check("new controller, old Solo there: still updated", "solo solo", ["full install solo"], (), files, solo="3.0.0",
              pix="3.5.7", board="black", answers=[yes]),
        # the OpenIPC camera
        check("camera: downloaded first, flashed last", "camera camera camera done",
              ["saved mtd0.bin", "saved mtd1.bin", "camera 192.168.1.60", "camera restart"], ("No Solo",), files, cam={}, card5=True,
              answers=[cam, (CAMQ, "yes"), (CONNECT, "go")],
              order=("download all", "package controller", "camera settings from the controller", "restart controller",
                     "home network", "sysupgrade ok", "camera set up ch149")),
        check("camera with the other chip", "camera camera camera done", ["sysupgrade ok"], (), files, cam=dict(chip="ssc338q"),
              answers=[cam, (CAMQ, "yes"), (CONNECT, "go")]),
        check("Solo only: no camera question", "solo solo", (), (CAMQ, "download"), files, cam={}),
        check("both, camera skipped", "both solo camera skipped", ["tidy solo"], ("download", "home network", "sysupgrade"), files, cam={},
              answers=[both, (CAMQ, "skip")]),
        check("camera question unanswered: nothing changed", "STOP Nothing", (), ("package", "download"), files, cam={}, answers=[cam]),
        check("no firmware: goes on without the camera", "camera camera camera skipped", ["download all", "package controller"],
              ("camera settings", "sysupgrade"), files, cam=dict(fw=False),
              answers=[cam, (CAMQ, "yes"), ("The camera firmware could not be downloaded", "skip")]),
        check("no firmware at first, downloaded at the end", "camera camera camera done", ["firmware ssc30kq", "sysupgrade ok"],
              (), files, cam=dict(fw=False, later=True),
              answers=[cam, (CAMQ, "yes"), ("The camera firmware could not be downloaded", "later"), (CONNECT, "go")],
              order=("package controller", "home network", "firmware ssc30kq")),
        check("no firmware at all: stops before the camera is touched", "STOP The firmware for the camera's chip (ssc30kq)",
              ["package controller"], ("saved", "sysupgrade"), files, cam=dict(fw=False),
              answers=[cam, (CAMQ, "yes"), ("The camera firmware could not be downloaded", "later"), (CONNECT, "go")]),
        check("no firmware, not answered: nothing changed", "STOP Nothing", ["download all"], ("package",), files, cam=dict(fw=False),
              answers=[cam, (CAMQ, "yes")]),
        check("camera not found: asks again, then skipped", "camera camera camera skipped", ["Connect the camera | Connect the camera"],
              ("sysupgrade",), files, cam=dict(there=False), answers=[cam, (CAMQ, "yes"), (CONNECT, ["go", "skip"])]),
        check("camera refuses the firmware: says so", "STOP The camera did not take the new firmware, it still runs its old one: "
              "sysupgrade: wrong image", ["sysupgrade refused"], ("camera set up",), files, cam=dict(takes=False),
              answers=[cam, (CAMQ, "yes"), (CONNECT, "go")]),
        check("camera doesn't come back: says where its flash is", "STOP The camera has not come back", ["sysupgrade ok"],
              ("camera set up",), files, cam=dict(back=False), answers=[cam, (CAMQ, "yes"), (CONNECT, "go")]),
        check("no cameras (tests): no camera question", "camera camera", (), (CAMQ,), files, answers=[cam]),
        check("both, OpenIPC used last: its Wi-Fi stays on for the check", "both solo", (), (), files, last_boot="camera",
              answers=[both], order=("last-boot solo", "restart controller", "last-boot camera")),
        check("both, Solo used last: stays so", "both solo", ["last-boot solo"], ("last-boot camera",), files, answers=[both]),
        check("Solo only: last-boot untouched", "solo solo", (), ("last-boot",), files, last_boot="camera"),
        check("controller away for 3 minutes: says how to reconnect", "solo solo", ["hold Preset 1 + Preset 2", "SoloLink_PRETEND"],
              (), files, slow=200),
        check("controller back soon: no such notice", "solo solo", (), ("Preset 1",), files),
        # which camera it is, before anything is written
        check("Sphere Link: named, with its firmware", "flash camera camera done", ["Eachine Sphere Link (most likely)", "imx335",
              "openipc.ssc30kq-nor-wfbng"], ("RunCam",), files, cam={}, answers=[(CONNECT, "go")], pick=(0, 0, 1)),
        check("RunCam WiFiLink 2: named, with its firmware", "flash camera camera done", ["RunCam WiFiLink 2 (most likely)",
              "openipc.ssc338q-nor-wfbng"], ("Sphere",), files, cam=dict(chip="ssc338q", sensor="imx415"),
              answers=[(CONNECT, "go")], pick=(0, 0, 1)),
        check("another sensor: only the chip's cameras", "flash camera camera done", ["not known; this chip is in: RunCam"],
              ("most likely",), files, cam=dict(chip="ssc338q", sensor=""), answers=[(CONNECT, "go")], pick=(0, 0, 1)),
        check("wrong camera: not flashed, nothing saved or written", "flash camera camera skipped", ["Flash this camera?"],
              ("saved mtd", "sysupgrade", "camera restart"), files, cam={}, answers=[(CONNECT, "go"), (FLASHQ, "skip")], pick=(0, 0, 1)),
        # new firmware waits until its owner has accepted the license and chosen a password
        check("owner claims the camera after flashing", "flash camera camera done", ["terminal 192.168.1.60", "login kept"], (), files,
              cam=dict(claim="after"), pick=(0, 0, 1), answers=[(CONNECT, "go"), (CLAIMQ, "claimed")],
              order=("sysupgrade ok", "terminal 192.168.1.60", "camera set up ch149", "camera restart")),
        check("first start: opened again when the camera ends it", "flash camera camera done", ["login too", "camera set up"], (), files,
              cam=dict(claim="after"), pick=(0, 0, 1), answers=[(CONNECT, "go"), (CLAIMQ, ["ended", "ended", "claimed"])]),
        check("owner stops there: says how to go on", "STOP The camera has its new firmware, but is not set up", ["sysupgrade ok"],
              ("camera set up",), files, cam=dict(claim="after"), pick=(0, 0, 1), answers=[(CONNECT, "go"), (CLAIMQ, None)]),
        check("flashed earlier: claimed, only set up", "flash camera camera setup", ["camera set up ch149", "camera restart",
              "already runs OpenIPC WFB-NG"], ("sysupgrade", "saved mtd"), files, cam=dict(claim="now", build="wfbng"), pick=(0, 0, 1),
              answers=[(CONNECT, "go"), (CLAIMQ, "claimed"), (FLASHQ, "setup")]),
        # the tick boxes
        check("ticked Solo", "solo solo", ["package controller --vehicle solo", "tidy solo"], (CAMQ, "download"), files, cam={},
              pick=(1, 0, 0)),
        check("ticked OpenIPC", "camera camera", ["package controller --vehicle camera"], (CAMQ, "tidy solo", "download"), files,
              cam={}, card5=True, pick=(0, 1, 0)),
        check("ticked Solo and OpenIPC", "both solo", ["package controller --vehicle ask", "tidy solo"], (CAMQ, "download"), files,
              cam={}, pick=(1, 1, 0)),
        check("ticked Solo and camera", "solo solo camera done", ["package controller --vehicle solo", "camera restart"], (CAMQ,),
              files, cam={}, answers=[(CONNECT, "go")], pick=(1, 0, 1)),
        check("ticked OpenIPC and camera", "camera camera camera done", ["camera restart"], (CAMQ, "tidy solo"), files, cam={},
              card5=True, answers=[(CONNECT, "go")], pick=(0, 1, 1),
              order=("download all", "package controller", "restart controller", "home network", "sysupgrade ok")),
        check("ticked all three", "both solo camera done", ["package controller --vehicle ask", "tidy solo", "camera restart"],
              (CAMQ,), files, cam={}, answers=[(CONNECT, "go")], pick=(1, 1, 1)),
        check("ticked camera alone: controller left alone", "flash camera camera done", ["saved mtd0.bin", "camera restart"],
              (CAMQ, "package", "restart controller", "restart solo", "tidy", "update"), files, cam={}, answers=[(CONNECT, "go")],
              pick=(0, 0, 1), order=("download all", "camera settings from the controller", "home network", "sysupgrade ok",
                                     "camera set up ch149")),
        check("camera alone, no Solo-NG on the controller: stops", "STOP This controller does not have Solo-NG yet", (),
              ("package", "sysupgrade", "home network", "camera settings"), files, cam={}, no_ng=True, pick=(0, 0, 1)),
        check("camera alone, older Solo-NG: stops", "STOP The camera settings of the Solo-NG", (),
              ("package", "sysupgrade", "home network"), files, cam={}, old_ng=True, pick=(0, 0, 1)),
        check("camera alone, no firmware: stops", "STOP Nothing was changed", (), ("camera settings", "sysupgrade"), files,
              cam=dict(fw=False), answers=[("The camera firmware could not be downloaded", "skip")], pick=(0, 0, 1)),
        check("camera alone, controller not found: stops", "STOP No controller found", (), ("sysupgrade",), files, cam={},
              joined=False, pick=(0, 0, 1)),
        engine.picked(0, 0, 0)[0] is None,
    ]
    return all(r)


def part1b():
    """The networks the camera is looked for on."""
    r = []
    for ip, n, want in (("192.168.7.20", 22, "192.168.4 192.168.5 192.168.6 192.168.7"), ("192.168.1.20", 24, "192.168.1"),
                        ("192.168.3.9", 23, "192.168.2 192.168.3"), ("10.0.9.4", 8, "10.0.8 10.0.9 10.0.10 10.0.11"),
                        ("192.168.7.20", None, "192.168.4 192.168.5 192.168.6 192.168.7")):
        ok = " ".join(camera.blocks(ip, n)) == want
        print("%-62s %s" % ("camera search: %s/%s" % (ip, n), "ok" if ok else "FAILED"))
        r.append(ok)
    return all(r)


def part2():
    import paramiko
    root = Path(tempfile.mkdtemp())

    class Server(paramiko.ServerInterface):
        def get_allowed_auths(self, u): return "password"
        def check_auth_password(self, u, p): return paramiko.AUTH_SUCCESSFUL if p == "changed" else paramiko.AUTH_FAILED
        def check_channel_request(self, k, i): return paramiko.OPEN_SUCCEEDED
        def check_channel_exec_request(self, ch, cmd):
            def go():
                if cmd == b"hang":
                    return
                if cmd == b"die":
                    ch.get_transport().close()
                    return
                ch.sendall(b"one\r\ntw")
                ch.sendall(b"o\n")
                ch.send_exit_status(3)
                ch.close()
            threading.Timer(0.1, go).start()
            return True

    class Handle(paramiko.SFTPHandle):
        pass

    class Files(paramiko.SFTPServerInterface):
        def open(self, path, flags, attr):
            h = Handle(flags)
            h.readfile = h.writefile = open(root / path.strip("/"), "wb+" if flags & os.O_WRONLY or flags & os.O_RDWR else "rb")
            return h
        def stat(self, path):
            return paramiko.SFTPAttributes.from_stat(os.stat(root / path.strip("/")))
        lstat = stat

    key = paramiko.ECDSAKey.generate()
    ls = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                c, _ = ls.accept()
            except OSError:
                return
            t = paramiko.Transport(c)
            t.add_server_key(key)
            t.set_subsystem_handler("sftp", paramiko.SFTPServer, Files)
            try:
                t.start_server(server=Server())
            except (paramiko.SSHException, EOFError):
                pass
    threading.Thread(target=serve, daemon=True).start()

    port = ls.getsockname()[1]
    link.HOST.update(controller="127.0.0.1", solo="127.0.0.1")
    link.PORT.update(controller=port, solo=port)
    link.netsh = lambda *a: (1, "")

    class Ui(World):
        def ask_password(self, title, text):
            self.asked.append(text)
            return ["wrong", "changed"][len(self.asked) - 1]
    ui = Ui()
    con = link.SshLink(ui, "factory")
    ok = True

    def t(name, good):
        nonlocal ok
        ok = ok and good
        print("%-62s %s" % (name, "ok" if good else "FAILED"))
    try:
        con.login("solo", ask=False)
        t("changed password, not asking: refused", False)
    except LinkError:
        t("changed password, not asking: refused", True)
    con.login("controller")
    t("asks for a changed password, again after a wrong one", len(ui.asked) == 2 and "not right" in ui.asked[1])
    con.login("controller", ask=False)
    t("remembers it for this run", len(ui.asked) == 2)
    lines = []
    t("command: result, text, line by line", con.run("controller", "x", tell=lines.append) == (3, "one\ntwo\n") and lines == ["one", "two"])
    data, seen = os.urandom(200000), []
    con.put("controller", data, "/f.bin", seen.append)
    t("copy to the device and back", (root / "f.bin").read_bytes() == data and con.get("controller", "/f.bin") == data and seen[-1] == 1.0)
    for name, cmd in (("no answer: reported", "hang"), ("connection lost: reported", "die")):
        try:
            con.run("controller", cmd, timeout=1)
            t(name, False)
        except LinkError:
            t(name, True)
    t("logs in again by itself after that", con.run("controller", "x")[0] == 3)
    t("Wi-Fi names, also from a German Windows",
      link.ssids("    Beschreibung : x\n    SSID                   : SoloLink_ABC123\n    BSSID : 8a:dc\n") == ["SoloLink_ABC123"]
      and link.ssids("SSID 1 : \n    Network type : Infra\nSSID 2 : SoloLink_A\n") == ["SoloLink_A"])
    ls.close()
    said = {"-listallhardwareports": "Hardware Port: Ethernet\nDevice: en0\n\nHardware Port: Wi-Fi\nDevice: en1\n",
            "-getairportnetwork": "Current Wi-Fi Network: Home", "-setairportnetwork": "Failed to join network"}
    calls = []
    link.networksetup = lambda *a: calls.append(a) or said[a[0]]
    mac = link.MacWifi(ui)
    t("Mac: finds its Wi-Fi and the network to go back to", (mac.dev, mac.before) == ("en1", "Home"))
    t("Mac: doesn't guess a name", mac.join(None) is False and len(calls) == 2)
    t("Mac: saved password first, then the standard one", mac.join("SoloLink_A") is False
      and [c[2:] for c in calls[2:]] == [("SoloLink_A",), ("SoloLink_A", "sololink")])
    return ok


if __name__ == "__main__":
    a, b = part1() and part1b(), part2()
    print("PASS" if a and b else "FAIL", flush=True)
    os._exit(0 if a and b else 1)
