#!/usr/bin/env python
# /opt/solo-openipc/bin/vid_stop.py  (Solo drone, stock Python 2.7 only)
#
# Stop the stock video program (vidlaunch) cleanly, just before start-air.sh's
# "init 3". init kills it with SIGTERM, which vidlaunch doesn't handle: it dies with
# the HDMI capture still running. After SIGINT it shuts its pipeline down first (it
# exits within 0.1 s, bench 2026-12-10). In runlevel 4 init starts a new vidlaunch at
# once, and that one opens the camera about 0.2 s later, so freeze it (SIGSTOP) before
# it gets there. start-air.sh lets it go again once init's SIGTERM is waiting for it:
# it then dies without ever having touched the camera.
#
# Prints the pid of the frozen vidlaunch; exit 0 = frozen with the camera closed,
# 1 = not managed (start-air.sh then carries on as before). Nothing on disk changes.
import os
import signal
import sys
import time

NAME = "vidlaunch"
CAMERA = "/dev/video0"


def pids(name=NAME):
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if open("/proc/%s/comm" % d).read().strip() == name:
                    out.append(int(d))
            except IOError:
                pass
    return out


def camera_open(pid):
    try:
        for fd in os.listdir("/proc/%d/fd" % pid):
            try:
                if os.readlink("/proc/%d/fd/%s" % (pid, fd)) == CAMERA:
                    return True
            except OSError:
                pass
    except OSError:
        pass
    return False


def kill(pid, sig):
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


def main(tries=3):
    for i in range(tries):
        old = pids()
        for p in old:
            kill(p, signal.SIGINT)
        t_end = time.time() + 6.0
        while time.time() < t_end:
            now = pids()
            new = [p for p in now if p not in old]
            if new and not [p for p in now if p in old]:
                for p in new:
                    kill(p, signal.SIGSTOP)
                if len(new) == 1 and not camera_open(new[0]):
                    print new[0]
                    return 0
                # Too late, it already has the camera: let it run and ask it to
                # stop cleanly too (next round).
                for p in new:
                    kill(p, signal.SIGCONT)
                time.sleep(1.0)
                break
            time.sleep(0.01)
        else:
            break
    sys.stderr.write("vidlaunch not stopped cleanly (pids %s)\n" % pids())
    return 1


if __name__ == "__main__":
    sys.exit(main())
