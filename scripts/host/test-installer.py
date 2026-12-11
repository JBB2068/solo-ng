#!/usr/bin/env python3
# test-installer.py   (PC, run from the repo root; contacts no real device)
# Part 1: installer/engine.py against a pretend controller and Solo, with a pretend clock.
# Part 2: installer/link.py against a small SSH server on this PC (login, commands, copying).
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, "installer")
import engine
import link
from engine import LinkError, Setup, Stop

BUILD = {"controller": "3dr-controller-x", "solo": "3dr-solo-x"}


class World(object):
    """The two devices, the clock and the owner."""
    def __init__(self, ctrl="4.0.0", solo="4.0.0", answers=(), **k):
        self.t = 0
        self.v = {"controller": ctrl, "solo": solo}
        self.pix, self.board, self.armed, self.stm = "4.7.3", "black", "0", "4.0.0"
        self.card5, self.pending, self.pair_at, self.joined = False, 0, None, True
        self.flash_rc, self.arrives, self.bad_md5, self.drop = 0, None, 0, None
        self.no_return, self.flash_log, self.flash_at = False, [], None
        self.__dict__.update(k)
        self.down, self.back, self.mark, self.files, self.ran = {}, {}, set(), {}, []
        self.asked, self.notices, self.answers = [], [], dict(answers)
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
        self.asked.append(title)
        return self.answers.get(title)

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
            return 0, "4.0.0\n" if self.stm == "4.0.0" or self.t > self.stm else "1.2\n"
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
        elif "update-opensolo.sh prepare" in cmd:
            return 0, "ready\n"
        elif "update-opensolo.sh start" in cmd:
            self.update("controller", 6)
            if self.v["solo"]:
                self.down["solo"] = 1e9       # not paired any more
            return 0, "UPDATE STARTED\n"
        elif "MHz [161]" in cmd:
            return (0, "x") if self.card5 else (1, "")
        elif "FEC_START" in cmd:
            return 0, "CHANNEL=1      # x\nBANDWIDTH=HT20   # x\nLINK_ID=7669206\nFEC_START=8/14\n"
        elif "install.sh" in cmd:
            assert self.v[dev] == "4.0.0", "package on the old system"
            self.ran.append("package %s %s" % (dev, cmd.split("install.sh ")[1]))
        elif "reboot" in cmd:
            self.ran.append("restart " + dev)
            self.down[dev] = self.t + 70
        elif "boot.done" in cmd:
            return 0, ""
        return 0, ""


def check(name, want, expect=(), absent=(), files=None, **k):
    w = World(**k)
    s = Setup(w, w, files, w.deploy, sleep=w.sleep, clock=w.clock)
    try:
        got = s.run()
    except Stop as e:
        got = "STOP " + str(e)
    log = " | ".join(w.ran + w.asked + w.notices)
    bad = []
    if not got.startswith(want):
        bad.append("result: " + got)
    bad += ["missing: " + x for x in expect if x not in log]
    bad += ["should not be there: " + x for x in absent if x in log]
    if w.busy_on:
        bad.append("window still locked")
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
    for n in ("controller.tar.gz", "solo.tar.gz", "cube-info.py", "full_install.py", "update-opensolo.sh", "3dr-controller.tar.gz"):
        files[n] = os.path.join(d, n)
        Path(files[n]).write_text(n)
    yes, black = ("Update to Open Solo 4?", "yes"), ("Which Cube is in the Solo?", "black")
    green, cam = ("Which Cube is in the Solo?", "green"), ("What will this controller fly?", "camera")
    asolo = ("What will this controller fly?", "solo")
    up = ("deploy", "full install", "update")
    r = [
        check("both up to date: no questions", "solo", ["package controller --vehicle solo", "package solo --drone-key /log/solo-ng-install/drone.key "
              "--set CHANNEL=1 --set BANDWIDTH=HT20 --set LINK_ID=7669206 --set VIDEO_FEC_K=8 --set VIDEO_FEC_N=14", "restart solo | restart controller"], up + ("?",), files),
        check("both old, 3DR software: black Cube without asking", "solo", ["deploy | solo's key on the controller | full install solo", "Pair button",
              "package controller", "package solo"], ["Which Cube"], files, ctrl="2.4.2", solo="2.4.2", pix="1.5.3", board="?", answers=[yes]),
        check("old Solo, ArduCopter that gives its board: green", "solo", ["full install green"], ["Which Cube"], files, solo="3.0.0", board="green", answers=[yes]),
        check("old Solo, 3.5.7: asks, black", "solo", ["Which Cube", "full install solo"], (), files, solo="3.0.0", pix="3.5.7", board="?", answers=[yes, black]),
        check("old Solo, 3.5.7: asks, green", "solo", ["Which Cube", "full install green"], (), files, solo="3.0.0", pix="3.5.7", board="?", answers=[yes, green]),
        check("Cube question stopped: nothing changed", "STOP Nothing", ["Which Cube"], up + ("package",), files, solo="3.0.0", pix="3.5.7", board="?"),
        check("update not confirmed: nothing changed", "STOP Nothing", (), ("deploy", "full install", "package"), files, solo="2.4.2"),
        check("armed: stops", "STOP The Solo is ARMED", (), up + ("package",), files, armed="1"),
        check("controller alone, old, camera", "camera", ["update controller", "package controller --vehicle camera"], ["full install", "package solo"], files,
              ctrl="2.4.2", solo=None, card5=True, answers=[yes, cam]),
        check("camera, stock card: restarts and comes back", "camera", ["restart controller"], ["restart solo"], files, solo=None, answers=[cam]),
        check("old controller, new Solo: only the controller, pair again", "solo", ["update controller", "Pair button", "package solo"], ["full install"], files,
              ctrl="2.4.2", pair_at="asked", answers=[yes]),
        check("Solo switched on later", "solo", ["package solo"], (), files, solo=None, arrives=200, answers=[asolo]),
        check("Solo never comes", "STOP The Solo did not connect", (), ("package",), files, solo=None, answers=[asolo]),
        check("no controller", "STOP No controller", (), ("package",), files, joined=False),
        check("images not copied completely: old system stays", "STOP Copying Open Solo 4", ["deploy"], ["full install", "package"], files, solo="2.4.2", drop="deploy", answers=[yes]),
        check("Full Install refuses", "STOP The update did not start: no battery", (), ["package"], files, solo="2.4.2", flash_rc=1, answers=[yes]),
        check("connection lost as it restarts: looks at the result", "solo", ["package solo"], (), files, solo="2.4.2", drop="end", answers=[yes]),
        check("Full Install refuses while the PC has no Wi-Fi", "STOP The update did not start: no battery", (), ["package"], files, solo="2.4.2", flash_rc=1, drop="wifi", answers=[yes]),
        check("controller doesn't come back", "STOP The controller did not come back", (), ["package"], files, solo="2.4.2", no_return=True, answers=[yes]),
        check("waits for the screen firmware", "solo", ["package controller"], (), files, stm="writing"),
        check("waits for the Cube after the first start", "solo", ["package solo"], (), files, solo="2.4.2", pending=20, answers=[yes]),
        check("Cube gave up: says so", "STOP The flight controller (Cube)", (), ["package"], files, pending="gave_up"),
        check("damaged copy: copied again", "solo", ["package solo"], (), files, bad_md5=2),
        check("copy always damaged: stops", "STOP Copying", (), ["package"], files, bad_md5=99),
    ]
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
    real = paramiko.SSHClient.connect
    paramiko.SSHClient.connect = lambda self, host, **k: real(self, "127.0.0.1", port=port, **k)
    link.HOST = {"controller": "127.0.0.1", "solo": "127.0.0.1"}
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
    # The Mac's Wi-Fi (networksetup), with pretend answers.
    prof = json.dumps({"SPAirPortDataType": [{"spairport_airport_interfaces": [{
        "_name": "en0", "spairport_current_network_information": {"_name": "Home"},
        "spairport_airport_other_local_wireless_networks": [{"_name": "SoloLink_9F"}, {"_name": "Cafe"}]}]}]})
    said = []

    def fake(*a):
        said.append(a)
        return {"-listallhardwareports": (0, "Hardware Port: Ethernet\nDevice: en0\n\nHardware Port: Wi-Fi\nDevice: en1\n"),
                "-getairportnetwork": (0, "Current Wi-Fi Network: Home\n"),
                "SPAirPortDataType": (0, prof),
                "-listpreferredwirelessnetworks": (0, "Preferred networks on en1:\n\tHome\n")}.get(a[1], (0, ""))
    link.mac = fake
    link.port_open, real_open = (lambda *a, **k: True), link.port_open
    real_sleep, link.time.sleep = link.time.sleep, (lambda s: None)
    w = link.MacWifi(ui)
    t("Mac: Wi-Fi card, network before", w.dev == "en1" and w.before == "Home")
    t("Mac: joins the only SoloLink in reach, factory password", w.join() and
      ("networksetup", "-setairportnetwork", "en1", "SoloLink_9F", "sololink") in said)
    w.restore()
    t("Mac: back to the network before", said[-1] == ("networksetup", "-setairportnetwork", "en1", "Home"))
    link.port_open, link.time.sleep = real_open, real_sleep
    ls.close()
    return ok


if __name__ == "__main__":
    a, b = part1(), part2()
    print("PASS" if a and b else "FAIL", flush=True)
    os._exit(0 if a and b else 1)
