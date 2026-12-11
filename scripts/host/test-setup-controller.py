#!/usr/bin/env python3
# test-setup-controller.py   (Windows PC, run from the repo root; no controller needed)
# Runs setup-controller.ps1 against a pretend controller and Solo: ssh, scp, netsh and Solo
# Web Utility's installer are replaced by stand-ins that keep their state in a temporary
# folder. Nothing real is contacted.
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SSID = "SoloLink_PRETEND"
KNOWN = Path("scripts/host/known_hosts_" + SSID)
CONF = 'CHANNEL=1      # x\nBANDWIDTH=HT20   # x\nLINK_ID=7669206\nFEC_START=8/14\n'


def known_host_ok(args, dev):
    """ssh's accept-new: a new host is remembered, a changed one refused."""
    f = Path([a for a in args if a.startswith("UserKnownHostsFile=")][0].split("=", 1)[1])
    if f.exists():
        return f.read_text() == str(dev["hostkey"])
    f.write_text(str(dev["hostkey"]))
    return True


def stub(tool, args):
    """What the stand-in ssh / scp / netsh / utility answers."""
    d = Path(os.environ["FAKE_DIR"])
    s = json.loads((d / "state.json").read_text())
    line = " ".join(args)
    rc, out, err = 0, "", ""
    who = "solo" if ("solo" in args or any(a.startswith("solo:") for a in args)) else "ctrl"
    dev = s[who]
    if tool == "netsh":
        out = "    State                  : connected\n    SSID                   : " + SSID + "\n" if "interfaces" in line else ""
    elif tool == "utility":          # its Full Install: both come back new
        s["log"].append("utility full install")
        if not s.get("utility_rc"):
            for x in (s["ctrl"], s["solo"]):
                x.update(version=x["after"], key=False, hostkey=2)
            s["pending"] = s.get("pending_after", 0)
    elif not dev["there"]:
        rc, err = 255, "ssh: connect to host port 22: Connection timed out\n"
    elif not known_host_ok(args, dev):
        rc, err = 255, "Host key verification failed.\n"
    elif tool == "scp":
        rc = 0 if dev["key"] else 255
        if "3dr-" in line:
            s["log"].append(who + " image")
            rc = rc or s.get("image_rc", 0)
        elif args[-2].startswith("artoo:") and args[-2].endswith("drone.key"):
            Path(args[-1]).write_bytes(b"k" * 64)
    elif "PubkeyAuthentication=no" in line:
        sys.stdin.read()
        dev["key"], out = True, "KEY ADDED\n"
        s["log"].append(who + " key")
    elif not dev["key"]:
        rc, err = 255, "root@10.1.1.1: Permission denied (publickey,password).\n"
    elif "cat /VERSION" in line:
        out = dev["version"] + "\n3dr-controller-imx6solo-3dr-artoo\n"
    elif "cat /STM_VERSION" in line:
        s["stm"] -= 1
        out = "OpenSolo-4.0.0\n" if s["stm"] < 0 else "0.6.14\n"
        s["log"].append("stm " + out.strip())
    elif "update-opensolo.sh start" in line:
        s["log"].append(who + " start")
        out = "UPDATE STARTED\n"
        dev.update(version=dev["after"], key=False, hostkey=2)
    elif "/PIX_VERSION" in line:
        out = "VER=%s\nARMED=%s\nBOARD=%s\n" % (s["pix"], s["armed"], s["board"])
    elif "pending_cube" in line:
        out = "WAITING\n" if s["pending"] else "CLEAR\n"
        if s["pending"]:
            s["pending"] -= 1
            s["log"].append("cube pending")
    elif "grep -E" in line and "openipc.conf" in line:
        out = CONF
    elif "MHz" in line:
        out = "* 5805 MHz [161]\n" if s["card5"] else ""
    elif "solo-ng-solo/install.sh" in line:
        s["log"].append("solo install" + line.split("drone.key", 1)[-1])
    elif "install.sh" in line:
        s["log"].append("ctrl install" + "".join(" " + w for w in ("--check", "--vehicle solo", "--vehicle camera") if w in line))
    (d / "state.json").write_text(json.dumps(s))
    sys.stdout.write(out)
    sys.stderr.write(err)
    return rc


def run(name, want_rc, want_log, want_text=(), args=(), answer="", c="4.0.0", s=None, ckey=True, skey=True,
        cafter="4.0.0", safter="4.0.0", utility="utility.cmd", **more):
    d = Path(tempfile.mkdtemp(prefix="setupctl_"))
    st = {"ctrl": {"there": True, "key": ckey, "version": c, "after": cafter, "hostkey": 1},
          "solo": {"there": s is not None, "key": skey, "version": s or "", "after": safter, "hostkey": 1},
          "pending": 0, "pix": "1.3.1", "armed": "0", "board": "?", "card5": True, "stm": 0, "log": []}
    st.update(more)
    (d / "state.json").write_text(json.dumps(st))
    for t in ("ssh", "scp", "netsh", "utility"):
        (d / (t + ".cmd")).write_text('@"%s" "%s" --stub %s %%*\n' % (sys.executable, Path(__file__).resolve(), t))
    env = dict(os.environ, FAKE_DIR=str(d), SOLO_NG_TEST_WAIT="0.02", PATH=str(d) + ";" + os.environ["PATH"])
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        "scripts/host/setup-controller.ps1", "-Ssid", SSID, "-Utility", str(d / utility), *args],
                       input=answer, capture_output=True, text=True, env=env, timeout=600)
    log = json.loads((d / "state.json").read_text())["log"]
    shutil.rmtree(d, ignore_errors=True)
    for f in KNOWN.parent.glob(KNOWN.name + "*"):
        f.unlink()
    good = r.returncode == want_rc and log == want_log and all(t in r.stdout for t in want_text)
    print(("ok    " if good else "FAIL  ") + name, flush=True)
    if not good:
        print("   rc", r.returncode, "\n   got ", log, "\n   want", want_log, "\n", r.stdout[-1500:], r.stderr[-800:])
    return good


def main():
    cup = ["ctrl image", "ctrl start"]
    full = ["utility full install", "ctrl key"]
    solo_in = "solo install --set CHANNEL=1 --set BANDWIDTH=HT20 --set LINK_ID=7669206 --set VIDEO_FEC_K=8 --set VIDEO_FEC_N=14"
    both_in = ["ctrl install --vehicle solo", solo_in]
    cam_in = ["ctrl install --vehicle camera"]
    ok = [
        # with a Solo
        run("Solo and controller on Open Solo 4: installs both halves", 0, both_in, s="4.0.0"),
        run("no keys yet: adds both, then installs", 0, ["ctrl key", "solo key"] + both_in, s="4.0.0", ckey=False, skey=False),
        run("both old: the utility's Full Install, then both halves", 0,
            full + ["stm 0.6.14", "stm OpenSolo-4.0.0", "solo key"] + both_in, ["Cube: black (firmware 1.3.1)", "BLACK Cube", "LEAVE EVERYTHING ON"], ["-Yes"], c="2.4.2", s="2.4.2", stm=1),
        run("only the Solo is old: the same", 0, full + ["stm OpenSolo-4.0.0", "solo key"] + both_in, args=["-Yes"], s="2.4.2"),
        run("Cube updated after the restart: waits for it", 0, full + ["stm OpenSolo-4.0.0", "solo key", "cube pending", "cube pending"] + both_in,
            ["The Cube is still to be updated"], ["-Yes"], c="2.4.2", s="2.4.2", pending_after=2),
        run("only the controller is old: no utility", 0, cup + ["ctrl key", "stm OpenSolo-4.0.0"] + both_in, args=["-Yes"], c="2.4.2", s="4.0.0"),
        run("Full Install not done: no install", 1, ["utility full install"], ["no finished Full Install"], ["-Yes"], c="2.4.2", s="2.4.2", utility_rc=1),
        run("no utility installer: nothing changed", 1, [], ["was not found"], ["-Yes"], s="2.4.2", utility="none.exe"),
        run("update not confirmed: nothing changed", 1, [], ["erases the settings", "PROPS OFF", "nothing changed"], answer="no\n", c="2.4.2", s="2.4.2"),
        run("the Solo's update didn't take: no install", 1, full + ["stm OpenSolo-4.0.0", "solo key"], ["did not take"], ["-Yes"], s="2.4.2", safter="2.4.2"),
        run("ArduCopter 4 on a green Cube: by its board name", 0, full + ["stm OpenSolo-4.0.0", "solo key"] + both_in,
            ["Cube: green (firmware 4.0.1)", "GREEN Cube"], ["-Yes"], s="3.0.0", pix="4.0.1", board="green"),
        run("ArduCopter 4 on a black Cube: by its board name", 0, full + ["stm OpenSolo-4.0.0", "solo key"] + both_in,
            ["Cube: black (firmware 4.0.1)", "BLACK Cube"], ["-Yes"], s="3.0.0", pix="4.0.1", board="black"),
        run("ArduCopter 3.5.7: can be either, asks", 0, full + ["stm OpenSolo-4.0.0", "solo key"] + both_in,
            ["can't tell (firmware 3.5.7)", "GREEN Cube"], ["-Yes"], answer="g\n", s="3.0.0", pix="3.5.7"),
        run("Cube version unknown, no clear answer: nothing changed", 1, [], ["can't tell (firmware unknown)", "nothing changed"],
            ["-Yes"], answer="\n", s="2.4.2", pix=""),
        run("Solo armed: stops", 1, [], ["the Solo is ARMED"], ["-Yes"], s="4.0.0", armed="1"),
        # camera only
        run("no Solo, answers C: camera set-up", 0, cam_in, ["What will it fly?"], answer="c\n"),
        run("camera, stock card: says the 5 GHz card is needed", 0, cam_in, ["needs the 5 GHz card"], ["-Vehicle", "camera"], card5=False),
        run("camera, old controller: updates it first", 0, cup + ["ctrl key", "stm OpenSolo-4.0.0"] + cam_in, args=["-Vehicle", "camera", "-Yes"], c="0.6.12"),
        run("no Solo, no clear answer: nothing changed", 1, [], ["nothing changed"], answer="\n"),
        # general
        run("check, both old: nothing changed", 0, [], ["would be installed first on: solo, controller"], ["-Check"], c="2.4.2", s="2.4.2"),
        run("check, all current", 0, ["ctrl install --check --vehicle solo"], args=["-Check"], s="4.0.0"),
        run("image copy fails: not started", 1, ["ctrl image"], ["still runs its old system"], ["-Yes", "-Vehicle", "camera"], c="2.4.2", image_rc=1),
        run("controller's update didn't take: no install", 1, cup + ["ctrl key"], ["did not take"], ["-Yes", "-Vehicle", "camera"], c="2.4.2", cafter="2.4.2"),
    ]
    print("PASS" if all(ok) else "FAILED")
    return 0 if all(ok) else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--stub"]:
        sys.exit(stub(sys.argv[2], sys.argv[3:]))
    sys.exit(main())
