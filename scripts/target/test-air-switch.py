#!/usr/bin/env python
# test-air-switch.py DIR [IP]   (Python 2.7, any Linux; DIR holds vid_stop.py and air_ctl.py)
# IP = this machine's address for the UDP part: 10.1.1.1 on the controller in stock mode, where
# the MASQUERADE rule rewrites 127.0.0.1. Default 127.0.0.1.
# Offline test of the Solo's switch fixes with stand-in processes. Touches no real service.
import ctypes
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
D = sys.argv[1]
IP = sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1"
sys.path.insert(0, D)
T = tempfile.mkdtemp()
CAM = T + "/cam"
open(CAM, "w").close()
fails = []


def check(name, ok, extra=""):
    print "%s  %s %s" % ("ok  " if ok else "FAIL", name, extra)
    sys.stdout.flush()
    if not ok:
        fails.append(name)


CHILD = """
import ctypes, os, signal, sys, time
ctypes.CDLL(None).prctl(15, sys.argv[1], 0, 0, 0)
log = open(sys.argv[3], "a")
if sys.argv[5] == "int":
    def stop(*a):
        log.write("clean %d\\n" % os.getpid()); log.flush(); os._exit(0)
    signal.signal(signal.SIGINT, stop)
elif sys.argv[5] == "deaf":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
time.sleep(float(sys.argv[4]))
f = open(sys.argv[2])
log.write("camera %d\\n" % os.getpid()); log.flush()
time.sleep(120)
"""


def child(name, delay, mode):
    return subprocess.Popen([sys.executable, "-c", CHILD, name, CAM, T + "/log", str(delay), mode],
                            close_fds=True)


# ---- vid_stop.py against a fake init that respawns a fake vidlaunch
import vid_stop
vid_stop.NAME = "vidtest"
vid_stop.pids.__defaults__ = ("vidtest",)
vid_stop.CAMERA = CAM


def fake_init(delay, mode, seconds):
    """Forked: keep one "vidtest" running, like init's respawn."""
    pid = os.fork()
    if pid:
        return pid
    end = time.time() + seconds
    p = child("vidtest", 0.0, mode)
    while time.time() < end:
        if p.poll() is not None:
            p = child("vidtest", delay, mode)
        time.sleep(0.01)
    p.kill()
    os._exit(0)


def cleanup(init):
    os.kill(init, signal.SIGKILL)
    os.waitpid(init, 0)
    for p in vid_stop.pids():
        os.kill(p, signal.SIGKILL)
    time.sleep(0.3)


for k in range(5):
    open(T + "/log", "w").close()
    init = fake_init(0.25, "int", 60)
    time.sleep(1.2)
    first = vid_stop.pids()
    out = T + "/out"
    so = os.dup(1)
    os.dup2(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), 1)
    rc = vid_stop.main()
    sys.stdout.flush()
    os.dup2(so, 1)
    txt = open(out).read().strip()
    time.sleep(0.8)
    lg = open(T + "/log").read().split("\n")
    now = vid_stop.pids()
    state = open("/proc/%s/stat" % txt).read().split()[2] if txt.isdigit() else "?"
    check("vid_stop round %d" % (k + 1), rc == 0 and now == [int(txt or 0)] and state == "T"
          and lg.count("camera %s" % txt) == 0 and "clean %d" % first[0] in lg, "(state %s)" % state)
    # what start-air.sh does: init's SIGTERM is pending, then let it go
    if txt.isdigit():
        os.kill(init, signal.SIGSTOP)
        os.kill(int(txt), signal.SIGTERM)
        pend = [l for l in open("/proc/%s/status" % txt) if l.startswith("ShdPnd:")][0]
        check("  SIGTERM shows as pending", subprocess.call(
            ["grep", "-q", "^ShdPnd:.*[1-9a-f]", "/proc/%s/status" % txt]) == 0, pend.strip())
        os.kill(int(txt), signal.SIGCONT)
        time.sleep(0.5)
        st = "gone"
        if os.path.exists("/proc/" + txt):
            st = open("/proc/%s/stat" % txt).read().split()[2]
        check("  exits without opening the camera", st in ("gone", "Z")
              and "camera " + txt not in open(T + "/log").read(), st)
    cleanup(init)

init = fake_init(0.25, "deaf", 60)
time.sleep(1.0)
t0 = time.time()
rc = vid_stop.main()
check("vidlaunch that ignores SIGINT: gives up", rc == 1 and time.time() - t0 < 10, "%.1f s" % (time.time() - t0))
cleanup(init)

# ---- air_ctl.py: idle detection and the video watchdog
import air_ctl
air_ctl.log = lambda m: logs.append(m)
logs = []
p = T + "/wfb_tx-video.log"


def wlog(counts, start=1000, extra=""):
    f = open(p, "w")
    f.write(extra)
    for i, n in enumerate(counts):
        f.write("%d\tPKT\t0:%d:%d:0:0:0:0\n" % (start + 1000 * i, n, n * 900))
    f.close()


now = time.time()
wlog([0] * 20)
check("idle: 20 s without input", air_ctl.video_idle(p, 12, now))
wlog([0] * 15 + [48] + [0] * 5)
check("idle: packets 5 s ago", not air_ctl.video_idle(p, 12, now))
wlog([0] * 6)
check("idle: only 6 s logged", not air_ctl.video_idle(p, 12, now))
wlog([0] * 6, extra="".join("%d\tPKT\t0:0:0:0:0:0:0\n" % (900000 + 1000 * i) for i in range(20)))
check("idle: an earlier run isn't counted", not air_ctl.video_idle(p, 12, now))
check("idle: log not written for 60 s", not air_ctl.video_idle(p, 12, now + 60))
check("idle: no log", not air_ctl.video_idle(T + "/none", 12, now))

cfg = dict(air_ctl.DEFAULTS, LOG_DIR=T)
air_ctl.ENCODER_PID = T + "/child"


def run_watch(mode, counts):
    e = child("gst-launch-0.10", 0.0, mode)
    open(T + "/child", "w").write("%d\n" % e.pid)
    time.sleep(0.6)
    w = air_ctl.VideoWatch(cfg)
    del logs[:]
    base = time.time()
    dead = None
    for s in range(40):
        wlog(counts)
        os.utime(p, (base + s, base + s))
        w.tick(base + s)
        time.sleep(0.05)
        if e.poll() is not None:
            dead = s
            break
    if e.poll() is None:
        e.kill()
    e.wait()
    return dead, list(logs), w


dead, l, w = run_watch("int", [0] * 20)
check("watchdog: idle encoder gets SIGINT", dead == 15 and len(l) == 1, "after %s s" % dead)
dead, l, w2 = run_watch("deaf", [0] * 20)
check("watchdog: hung encoder gets SIGKILL", dead == 19 and len(l) == 2, "after %s s" % dead)
dead, l, w3 = run_watch("int", [48] * 20)
check("watchdog: working encoder left alone", dead is None and not l)
cfg["VIDEO"] = "0"
dead, l, w4 = run_watch("int", [0] * 20)
check("watchdog: off with VIDEO=0", dead is None and not l)
cfg["VIDEO"], cfg["VIDEO_STALL_MAX"] = "1", "0"
dead, l, w5 = run_watch("int", [0] * 20)
check("watchdog: stops after its tries", dead is None and not l)

# ---- air_ctl.py main(): a start-air.sh that dies half-way is cleaned up at once
B = T + "/base"
os.makedirs(B)
for n in ("AIR_RUN", "AIR_STOPPED", "AIR_STATUS", "GOSTOCK_FILE", "UPLINK_FILE", "RUNLEVEL_FILE"):
    setattr(air_ctl, n, T + "/" + n)
air_ctl.BASE, air_ctl.CONF = B, T + "/none.conf"
air_ctl.TEMP_FILE = T + "/none"
air_ctl.DEFAULTS.update(CTL_PORT="35710", CTL_FROM=IP, LOG_DIR=T)
open(B + "/stop-air.sh", "w").write(
    'echo stop >> %s/calls\nrm -f %s/RUNLEVEL_FILE\ntouch %s/AIR_STOPPED\n' % (T, T, T))


def run_main(start):
    for n in ("AIR_RUN", "AIR_STOPPED", "RUNLEVEL_FILE", "calls"):
        if os.path.exists(T + "/" + n):
            os.remove(T + "/" + n)
    open(T + "/AIR_STOPPED", "w").close()       # left from the previous switch
    open(B + "/start-air.sh", "w").write('[ "$1" = --check ] && exit 0\n' + start)
    pid = os.fork()
    if pid == 0:
        air_ctl.log = lambda m: open(T + "/ctl.log", "a").write(m + "\n")
        air_ctl.main()
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(20)
    time.sleep(3)
    s.sendto("SOLO-NG ng", (IP, 35710))
    try:
        ans = s.recv(100)
    except socket.timeout:
        ans = "no answer"
    time.sleep(6)
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    return ans, open(T + "/calls").read().count("stop") if os.path.exists(T + "/calls") else 0


ans, n = run_main("echo 4 > %s/RUNLEVEL_FILE\nkill -SEGV $$\n" % T)
check("start-air.sh crash: stop-air.sh runs once", ans == "SOLO-NG ok" and n == 1, "%r, %d" % (ans, n))
ans, n = run_main("exit 1\n")
check("start-air.sh refused: nothing to undo", ans == "SOLO-NG ok" and n == 0, "%r, %d" % (ans, n))

shutil.rmtree(T)
print "FAILED: %s" % ", ".join(fails) if fails else "PASS"
sys.exit(1 if fails else 0)
