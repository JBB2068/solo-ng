#!/usr/bin/env python
# /opt/solo-openipc/bin/drone_pkg.py  (stock Python 2.7 only; also runs on 3 for its test)
#
# The drone package: the part of Solo Web Utility that runs on the Solo. The controller carries it
# (share/solo-drone.tar.gz) and installs, updates or removes it on the paired Solo, over the
# controller's own Wi-Fi with the stock root login (solo_holds.py). The settings page uses this.
#
#   python drone_pkg.py status             JSON: what is included, what is on the Solo, the last job
#   python drone_pkg.py install | remove   do it; progress goes to STATE, for the page to show
#   python drone_pkg.py opensolo CUBE      a Solo with 3DR's own software: Open Solo 4.0.0 with the Utility,
#                                          firmware for its Cube (CubeSolo / CubeGreen), then "install".
#                                          The files are in OS_DIR (make-solo-os.py), docs/new-solo.md
#
# Only in normal Solo mode with the Solo heard DISARMED; not hearing it counts as armed. The work on
# the Solo runs there by itself (package/drone/install.sh), so a dropped link can't stop it halfway:
# this only follows its status file. Its log: /log/solo-drone-install.log on the Solo.

import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tarfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import solo_holds

SHARE = "/opt/solo-openipc/share"
STATE = "/var/run/solo-openipc-drone.json"
NG_FLAG = "/var/run/solo-openipc-ng"
TLOG_PORT = 14583              # telem_ctrl's copy of the Solo's telemetry on lo
COPY_S, WORK_S = 240, 300
OS_DIR = "/log/solo-openipc/solo-os"   # too big for /opt
OS_COPY_S, BOOT_S, CUBE_S = 900, 900, 1500
CUBES = ("CubeSolo", "CubeGreen")
LOW_BATTERY = 40               # percent; the Solo must not go off while its system is written
POLL_S = 5
STARTING = "Starting"          # written by settings_server.py before it starts the job
# On the Solo. ROOT and SETSID only differ in the test.
ROOT = os.environ.get("SOLO_DRONE_ROOT", "")
PROBE = ("sed -n 1p {r}/VERSION; echo =; cat {r}/log/SoloWebUtility2/DRONE_PACKAGE 2>/dev/null; echo =; "
         "for d in {r}/log/SoloWebUtility2 {r}/usr/bin/SoloWebUtility2; do [ -e $d/version.json ] && "
         "sed -n 's/^ *\"version\": *\"\\([^\"]*\\)\".*/\\1/p' $d/version.json | head -n 1 && break; done; echo =; "
         "cat {r}/log/solo-drone-install.status 2>/dev/null; echo =; "
         "P={r}/log/firmware/pending_cube/pending.json; [ -f $P ] && {{ grep -q '\"gave_up\": *true' $P && echo failed || echo waiting; }}; echo =; "
         "cat {r}/log/updates/UPDATEFAILED 2>/dev/null; true")


class Stop(Exception):
    pass


def read(name):
    try:
        with open(os.path.join(SHARE, name)) as f:
            return f.read().strip()
    except IOError:
        return ""


def run(cmd, data=b""):
    """Output of a short command on the Solo, as text. Raises SoloError."""
    out = solo_holds.run(cmd, data)
    return out if isinstance(out, str) else out.decode("utf-8", "replace")


def probe():
    """What is on the Solo: {"os", "package", "utility", "status", "cube" ("" / waiting / failed: its
    firmware update), "refused" (why 3DR's updater did not take an image)}. Raises SoloError."""
    p = [x.strip() for x in run(PROBE.format(r=ROOT)).split("=\n")]
    p += [""] * (6 - len(p))
    return {"os": p[0], "package": p[1], "utility": p[2], "status": p[3], "cube": p[4], "refused": p[5]}


def is_open_solo(version):
    """Open Solo 4.0.0 or later, not 3DR's own software."""
    n = version.split(".")[0]
    return n.isdigit() and int(n) >= 4


def os_version():
    """The Open Solo files on this controller: their name, "" when there are none."""
    try:
        with open(os.path.join(OS_DIR, "VERSION")) as f:
            return f.read().strip()
    except IOError:
        return ""


def state():
    try:
        with open(STATE) as f:
            s = json.load(f)
    except (IOError, ValueError):
        return {}
    if s.get("busy"):
        try:
            os.kill(int(s.get("pid", 0)), 0)
            if s.get("text") == STARTING and time.time() - s.get("time", 0) > 20:
                raise OSError          # the page's server wrote that, the job itself never came
        except (OSError, ValueError):
            s.update(busy=False, ok=False, text="It stopped partway. Look at the version on the Solo and try again.")
    return s


def tell(action, text, busy=True, ok=None):
    d = json.dumps({"action": action, "text": text, "busy": busy, "ok": ok, "pid": os.getpid(), "time": int(time.time())})
    with open(STATE + ".new", "w") as f:
        f.write(d)
    os.rename(STATE + ".new", STATE)
    sys.stdout.write("%s %s: %s\n" % (time.strftime("%H:%M:%S"), action, text))
    sys.stdout.flush()


def why(e):
    e = str(e)
    if "assword" in e or "denied" in e or "auth" in e.lower():
        return "The Solo refused the login. Its root password was changed, so this can't reach it"
    if "no Solo paired" in e:
        return "No Solo is connected to this controller"
    return "The Solo did not answer (%s)" % e


def status():
    d = {"included": read("solo-drone.version"), "opensolo": os_version(), "job": state(), "reached": False, "error": ""}
    if os.path.exists(NG_FLAG):
        d["error"] = "Only in normal Solo mode"
        return d
    try:
        p = probe()
        d.update(reached=True, os=p["os"], package=p["package"], utility=p["utility"])
    except solo_holds.SoloError as e:
        d["error"] = why(e)
    return d


def armed(secs=5.0, info=None):
    """True / False from the Solo's heartbeats in the next seconds, None when there are none.
    info (a dict) also gets "battery", percent, if the Solo tells it."""
    import menu                    # its MAVLink reader checks the checksums
    s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800))
    s.bind(("lo", 0))
    s.settimeout(0.5)
    seen, end = [], time.time() + secs
    try:
        while time.time() < end and len(seen) < 3:
            try:
                p = bytearray(s.recv(65535))
            except socket.timeout:
                continue
            h = (p[0] & 15) * 4
            if len(p) < h + 8 or p[9] != 17 or struct.unpack(">H", bytes(p[h + 2:h + 4]))[0] != TLOG_PORT:
                continue
            for msgid, sysid, compid, pl in menu.mav_frames(bytes(p[h + 8:])):
                if msgid == 0 and compid == 1:
                    seen.append(bool(bytearray(pl)[6] & 128))
                elif msgid == 1 and compid == 1 and info is not None and len(pl) >= 31:
                    info["battery"] = struct.unpack("<b", bytes(pl[30:31]))[0]
    finally:
        s.close()
    return any(seen) if seen else None


def must_be_disarmed(info=None):
    if os.path.exists(NG_FLAG):
        raise Stop("This works only in normal Solo mode")
    a = armed(info=info)
    if a is None:
        raise Stop("No telemetry from the Solo, so it can't be seen to be disarmed")
    if a:
        raise Stop("The Solo is ARMED. Disarm it first")


def send(path, dest, secs):
    """One file to the Solo, checked there by size and md5. Raises Stop / SoloError."""
    h = hashlib.md5()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    args, env = solo_holds.ssh_args("cat > {d} && md5sum {d}".format(d=dest))
    with open(path, "rb") as f:
        with open(os.devnull, "wb") as null:
            p = subprocess.Popen(args, stdin=f, stdout=subprocess.PIPE, stderr=null, env=env, close_fds=True)
    t = threading.Timer(secs, p.kill)
    t.start()
    try:
        out = p.communicate()[0]
    finally:
        t.cancel()
    if p.returncode != 0 or h.hexdigest().encode() not in out:
        raise Stop("The copy did not arrive whole. Nothing was changed on the Solo; try again closer to it")


def copy():
    """The package to the Solo; checked there. Raises Stop / SoloError."""
    path = os.path.join(SHARE, "solo-drone.tar.gz")
    with open(path, "rb") as f:
        md5 = hashlib.md5(f.read()).hexdigest()
    if md5 != read("solo-drone.md5"):
        raise Stop("The drone package on this controller is damaged. Install the controller package again")
    send(path, ROOT + "/log/solo-drone.tgz", COPY_S)


def follow(action, job):
    """Wait for the script on the Solo: its last word, or Stop."""
    end, last = time.time() + WORK_S, ""
    while time.time() < end:
        time.sleep(2)
        try:
            w = probe()["status"].split(" ", 2)
        except solo_holds.SoloError:
            continue                  # the link may come and go: the Solo carries on
        if len(w) < 3 or w[0] != job:
            continue
        if w[1] == "ok":
            return w[2]
        if w[1] == "failed":
            raise Stop("On the Solo: " + w[2])
        if w[2] != last:
            last = w[2]
            tell(action, "On the Solo: " + last)
    raise Stop("No result from the Solo. Read the version again in a minute")


def start(script, job):
    """Run script from the unpacked package on the Solo, on its own there."""
    solo_holds.TIMEOUT = 60.0         # unpacking takes the Solo a few seconds
    run("cd {r}/log && rm -rf solo-drone-pkg && mkdir solo-drone-pkg && cd solo-drone-pkg && "
        "tar xzf ../solo-drone.tgz && cd solo-drone && md5sum -c MANIFEST.md5 >/dev/null && "
        "(setsid nohup sh {s} {j} > {r}/log/solo-drone-install.log 2>&1 < /dev/null &)".format(r=ROOT, s=script, j=job))
    solo_holds.TIMEOUT = 8.0


def remove_files():
    """uninstall.sh alone (for a Solo that has an earlier Utility, or when only removing)."""
    tar = tarfile.open(os.path.join(SHARE, "solo-drone.tar.gz"))
    try:
        for n in ("common.sh", "uninstall.sh"):
            run("mkdir -p {r}/log/solo-drone-pkg && cat > {r}/log/solo-drone-pkg/{n}".format(r=ROOT, n=n),
                tar.extractfile("solo-drone/" + n).read())
    finally:
        tar.close()


def wait_for(action, text, secs, done):
    """Ask the Solo until done(probe()) is true; it may be away (restarting). False when time is up."""
    tell(action, text)
    end = time.time() + secs
    while time.time() < end:
        time.sleep(POLL_S)
        try:
            p = probe()
        except solo_holds.SoloError:
            continue
        if done(p):
            return True
    return False


def open_solo(cube):
    """A Solo with 3DR's own software: Open Solo, the Cube's firmware, then the newest Utility."""
    act = "opensolo"
    tell(act, "Checking the Solo")
    if not os_version():
        raise Stop("The Open Solo files are not on this controller")
    if cube not in CUBES:
        raise Stop("Which Cube is in the Solo?")
    old = probe()["os"]
    if is_open_solo(old):
        raise Stop("This Solo has Open Solo %s already" % old)
    d = ROOT + "/log/solo-os"
    with open(os.path.join(OS_DIR, "MANIFEST.md5")) as f:
        names = [l.split(None, 1)[1].strip() for l in f if l.strip()]
    names = [n for n in names if n.startswith("arducopter_" + cube + "_") or not n.startswith("arducopter_")]
    size = sum(os.path.getsize(os.path.join(OS_DIR, n)) for n in names)
    free = run("df -k {r}/log | awk 'NR > 1 {{ n = $(NF-2) }} END {{ print n + 0 }}'".format(r=ROOT)).strip()
    if not free.isdigit() or int(free) * 1024 < size + (100 << 20):
        raise Stop("Not enough room on the Solo (%s KB free)" % free)

    def may_go():
        info = {}
        # A Solo from the box (0.6) stays in runlevel 3 with a newer controller: no RC link, so it can't
        # be armed from here, and no telemetry that could say so.
        if run("runlevel || true").split()[-1:] == ["3"]:
            return
        must_be_disarmed(info)
        if 0 < info.get("battery", -1) < LOW_BATTERY:
            raise Stop("The Solo's battery is at %d %%. Charge it to at least %d %% first" % (info["battery"], LOW_BATTERY))
    may_go()
    tell(act, "Copying Open Solo to the Solo (%d MB, a few minutes)" % (size >> 20))
    run("rm -rf {d} && mkdir -p {d}".format(d=d))
    for n in names:
        send(os.path.join(OS_DIR, n), d + "/" + n, OS_COPY_S)
    with open(os.path.join(OS_DIR, "MANIFEST.md5")) as f:
        run("cat > {d}/MANIFEST.md5".format(d=d), "".join(l for l in f if l.split(None, 1)[1].strip() in names).encode())
    may_go()                          # the copy takes a while
    job = "o%d" % int(time.time())
    run("(setsid nohup sh {d}/update.sh {j} {c} > {r}/log/solo-os-install.log 2>&1 < /dev/null &)".format(d=d, j=job, c=cube, r=ROOT))
    follow(act, job)
    refused = []

    def new_system(p):
        refused[:] = [p["refused"]] if p["refused"] else []
        return refused or is_open_solo(p["os"])
    if not wait_for(act, "The Solo restarts and installs Open Solo. Don't switch it off (about 5 minutes)", BOOT_S, new_system):
        raise Stop("The Solo has not come back on this controller's Wi-Fi with Open Solo. If its lights are still blinking fast, "
                   "wait. Otherwise switch it off and on, and if needed pair it again (Pair button, 5 seconds)")
    if refused:
        raise Stop("The Solo did not take the new system (%s). It still has version %s; try again" % (refused[0], old))
    if not wait_for(act, "Open Solo is on the Solo. It restarts once more and updates its Cube: the arm lights change colour "
                    "for a few minutes. Don't switch it off, unless they still change after 10 full minutes: then off and on once", CUBE_S, lambda p: p["cube"] != "waiting"):
        raise Stop("Open Solo is installed, but the Cube's update has not finished. Switch the Solo off and on and look again in "
                   "10 minutes; then press Update here")
    cube_failed = probe()["cube"] == "failed"
    run("rm -rf {d} {r}/log/updates/3dr-solo.tar.gz*".format(d=d, r=ROOT))
    for n in range(20):               # the Cube needs a moment after its update
        if armed() is False:
            break
    done = work("install", act)
    if cube_failed:
        raise Stop("Open Solo and Solo Web Utility are installed, but the Cube did not take its new firmware. "
                   "Use Cube Only on the Utility's firmware page. Don't fly before that")
    return "Open Solo 4.0.0 is on the Solo. %s. Calibrate before you fly" % done


def work(action, shown=None):
    shown = shown or action           # the job the page shows
    tell(shown, "Checking the Solo")
    p = probe()
    if action == "install" and not is_open_solo(p["os"]):
        raise Stop("The Solo needs Open Solo 4.0.0 or later first (it has '%s')" % p["os"])
    if action == "remove" and not (p["package"] or p["utility"]):
        raise Stop("There is nothing to remove on this Solo")
    must_be_disarmed()
    job = "%s%d" % (action[0], int(time.time()))
    if action == "install":
        tell(shown, "Copying to the Solo")
        copy()
        must_be_disarmed()            # the copy takes a while
        start("install.sh", job)
    else:
        remove_files()
        run("cd {r}/log/solo-drone-pkg && (setsid nohup sh uninstall.sh {j} > {r}/log/solo-drone-install.log 2>&1 < /dev/null &)"
            .format(r=ROOT, j=job))
    tell(shown, "Working on the Solo")
    follow(shown, job)
    p = probe()
    run("rm -rf {r}/log/solo-drone-pkg {r}/log/solo-drone.tgz".format(r=ROOT))
    if action == "install" and p["package"] != read("solo-drone.version"):
        raise Stop("The Solo reports version '%s', not the one just installed" % p["package"])
    if action == "remove" and (p["package"] or p["utility"]):
        raise Stop("The program is still on the Solo")
    return "Installed: " + p["package"] if action == "install" else "Removed from the Solo"


def main():
    what = sys.argv[1:]
    if what == ["status"]:
        print(json.dumps(status()))
        return 0
    if what not in (["install"], ["remove"]) and what[:1] != ["opensolo"]:
        sys.exit("usage: drone_pkg.py status | install | remove | opensolo CubeSolo | opensolo CubeGreen")
    s = state()
    if s.get("busy") and s.get("text") != STARTING:
        print("already running")
        return 1
    try:
        tell(what[0], open_solo("".join(what[1:])) if what[0] == "opensolo" else work(what[0]), False, True)
        return 0
    except Stop as e:
        tell(what[0], str(e), False, False)
    except solo_holds.SoloError as e:
        tell(what[0], why(e), False, False)
    except Exception as e:
        tell(what[0], "Stopped: %s" % e, False, False)
    return 1


if __name__ == "__main__":
    sys.exit(main())