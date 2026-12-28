#!/usr/bin/env python3
# bench-cockpit-video.py   (PC on the controller's SoloLink Wi-Fi, repo root)
#
# What does build/cockpit_video cost on the controller? PROPS OFF, Solo on and paired,
# HDMI monitor connected and showing the Solo's video (stock SoloLink mode).
#
#   wsl make -C build/cockpit_video arm
#   python scripts/host/bench-cockpit-video.py            four steps of 20 s
#   python scripts/host/bench-cockpit-video.py --play     also show it with ffplay, to film
#                                                         next to the HDMI monitor (delay)
#
# Steps: nothing extra, server without a viewer, 1 viewer, 2 viewers. For each: processor use
# of the whole controller and of the server, and the gaps between the stick packets to the Solo
# (the stm32 daemon's, UDP 5005). It installs nothing: one program in /tmp on the controller,
# stopped and removed at the end.
import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

DIR = "/tmp/cockpit-video-bench"
ap = argparse.ArgumentParser()
ap.add_argument("--secs", type=int, default=20, help="length of each step")
ap.add_argument("--play", action="store_true", help="show the first viewer's video with ffplay")
ap.add_argument("--binary", default="build/cockpit_video/cockpit_video.arm")
ap.add_argument("--ssid", help="controller added with add-controller-key.ps1, SoloLink_XXXXXX (default: scripts/host/known_hosts_artoo)")
ap.add_argument("--local", action="store_true", help="test of this script on Linux, without a controller")
args = ap.parse_args()
HOST = "127.0.0.1" if args.local else "10.1.1.1"
SSH = ["sh", "-c"] if args.local else ["ssh", "-F", "scripts/host/ssh_config", "artoo"]
if args.ssid:
    SSH[1:1] = ["-o", "UserKnownHostsFile=scripts/host/known_hosts_" + args.ssid]
URL = "http://%s:8090/api/video/" % HOST


def run(cmd, data=None, check=True):
    r = subprocess.run(SSH + [cmd], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=args.secs + 60)
    if check and r.returncode:
        raise RuntimeError("%s\n%s" % (cmd, (r.stdout + r.stderr).decode(errors="replace").strip()))
    return r.stdout.decode(errors="replace")


def status():
    with urllib.request.urlopen(URL + "status", timeout=5) as r:
        return json.load(r)


class Viewer(threading.Thread):
    def __init__(self, player=None):
        super().__init__(daemon=True)
        self.bytes, self.stop, self.player = 0, False, player

    def run(self):
        while not self.stop:
            try:
                with urllib.request.urlopen(URL + "h264", timeout=5) as r:
                    while not self.stop:
                        d = r.read1(65536)
                        if not d:
                            break
                        self.bytes += len(d)
                        if self.player:
                            self.player.stdin.write(d)
            except OSError:
                time.sleep(0.5)


def busy(a, b):
    """Processor use between two 'cpu ...' lines of /proc/stat, in percent."""
    a, b = [[int(x) for x in l.split()[1:9]] for l in (a, b)]
    d = [y - x for x, y in zip(a, b)]
    return 100.0 * (sum(d) - d[3] - d[4]) / max(1, sum(d))


def step(name, viewers, server=True):
    sent = [v.bytes for v in viewers]
    s0 = status() if server else None
    out = run("head -n 1 /proc/stat; %s/cockpit_video --sticks %d; head -n 1 /proc/stat" % (DIR, args.secs), check=False)
    s1 = status() if server else None
    cpu = [l for l in out.splitlines() if l.startswith("cpu ")]
    print("\n== %s" % name)
    print("   controller's processor: %.1f %% busy" % busy(*cpu))
    print("   " + (next((l for l in out.splitlines() if "stick" in l), "no stick numbers")))
    m = re.search(r"longest ([\d.]+)", out)
    res = {"cpu": busy(*cpu), "stick": float(m.group(1)) if m else None}
    if server:
        res["own"] = 100.0 * (s1["cpu_seconds"] - s0["cpu_seconds"]) / args.secs
        print("   of which the video server: %.1f %%" % res["own"])
    if viewers:
        kb = [(v.bytes - b) * 8 / 1000 / args.secs for v, b in zip(viewers, sent)]
        print("   video to the PC: %s kbit/s, %d packets lost on the way from the Solo, %d skips" % (
            " + ".join("%.0f" % k for k in kb), s1["lost_packets"] - s0["lost_packets"],
            s1["viewer_skips"] - s0["viewer_skips"]))
        print("   waiting in the server: %.1f ms on average, %.0f ms at most (since the start)" % (
            s1["queue_ms_avg"], s1["queue_ms_max"]))
        if not min(kb):
            print("   NO VIDEO: is the Solo on, and does HDMI show its picture?")
    return res


def main():
    player = None
    if args.play:
        if not shutil.which("ffplay"):
            sys.exit("ffplay is not installed on this PC")
        player = subprocess.Popen(["ffplay", "-loglevel", "error", "-fflags", "nobuffer", "-flags", "low_delay", "-framedrop",
                                   "-f", "h264", "-i", "-"], stdin=subprocess.PIPE)
    print("PROPS OFF. Copying the program to %s:%s ..." % (HOST, DIR))
    viewers = []
    try:
        run("mkdir -p %s && cat > %s/cockpit_video && chmod 755 %s/cockpit_video" % (DIR, DIR, DIR),
            open(args.binary, "rb").read())
        first = step("Nothing extra", [], server=False)
        run("cd %s && { ./cockpit_video --no-auth --listen %s > log 2>&1 < /dev/null & echo $! > pid; }; sleep 1; kill -0 $(cat pid) || { cat log; exit 1; }"
            % (DIR, HOST))
        step("Server on, nobody watching", [])
        last = None
        for n in (1, 2):
            viewers.append(Viewer(player if n == 1 else None))
            viewers[-1].start()
            time.sleep(3)
            last = step("%d watching" % n, viewers)
        print("\n2 watching against nothing extra: processor %+.1f points, longest stick gap %s -> %s ms" % (
            last["cpu"] - first["cpu"], first["stick"], last["stick"]))
    finally:
        for v in viewers:
            v.stop = True
        # only the program this script started
        run("cd %s 2>/dev/null && { [ -s pid ] && kill $(cat pid); sleep 1; cat log; cd /; rm -rf %s; }" % (DIR, DIR), check=False)
        print("Program stopped and removed from the controller.")
        if player:
            player.terminate()


if __name__ == "__main__":
    main()
