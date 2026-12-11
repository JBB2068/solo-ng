#!/usr/bin/env python
# /opt/solo-openipc/bin/camera.py  (stock Python 2.7 on the controller; also runs under Python 3)
#
# Read and change an OpenIPC camera's settings (Eachine Sphere Link) from the controller,
# over the WFB-NG IP tunnel that camera mode starts (camera 10.5.0.10). See docs/camera-settings.md.
#
# How: SSH to the camera with our own static dbclient (bin/dropbearmulti, build/build-dropbear.sh)
# and a key made on the controller (keys/camera_ed25519). The camera's root login must accept that
# key once (scripts/host/add-controller-key-to-camera.ps1). The shell commands are sent on stdin, so
# nothing is installed on the camera. Values are checked against the whitelist below before they
# leave the controller.
#
#   camera.py --key          make the key if missing, print its public line
#   camera.py --get          print the camera's settings as KEY=VALUE
#   camera.py --set K=V ...  change settings (same keys as --get)
#
# Video settings (majestic) reload at once (killall -1 majestic: the picture stops for about a
# second). Radio settings (wfb.yaml) restart the camera's wifibroadcast, which drops video and the
# tunnel for a few seconds.

import os
import subprocess
import sys
import threading

BASE = "/opt/solo-openipc"
DBM = BASE + "/bin/dropbearmulti"
KEY = BASE + "/keys/camera_ed25519"
SSH_HOME = BASE + "/etc/camera-ssh"      # dbclient's HOME (it keeps nothing we need there)
HOST = "10.5.0.10"
TIMEOUT = 15.0

# The controller's VPU decodes up to 1080p30: width x height x fps above this is refused.
MAX_PIXEL_RATE = 1920 * 1088 * 30

# key -> (where, [(value, label)]). where: "m" majestic (cli), "w" wfb.yaml (wifibroadcast cli)
SIZES = [("1280x720", "1280x720 (16:9)"), ("1280x960", "1280x960 (4:3)"),
         ("1440x1080", "1440x1080 (4:3)"), ("1920x1080", "1920x1080 (16:9)")]
SETTINGS = [
    ("video0.size", "m", SIZES),
    ("video0.fps", "m", [("30", "30 fps"), ("60", "60 fps")]),
    ("video0.bitrate", "m", [(str(b), "%g Mbps" % (b / 1000.0)) for b in      # kbps
                             (2000, 3000, 4000, 5000, 6000, 8000, 10000, 12000)]),
    ("video0.gopSize", "m", [("0.5", "0.5 s"), ("1", "1 s"), ("2", "2 s")]),
    ("video0.rcMode", "m", [("cbr", "Constant (CBR)"), ("vbr", "Variable (VBR)")]),
    ("video0.codec", "m", [("h264", "H.264")]),           # the i.MX6 VPU can't decode H.265
    ("image.mirror", "m", [("false", "Off"), ("true", "On")]),
    ("image.flip", "m", [("false", "Off"), ("true", "On")]),
    # RTL8812EU: iw txpower = value x 50 mBm (OpenIPC's wifibroadcast), so value / 2 = dBm
    ("wireless.txpower", "w", [(str(p), "%g dBm" % (p / 2.0)) for p in (10, 20, 30, 40, 50, 58)]),
    ("broadcast.mcs_index", "w", [(str(m), "MCS %d" % m) for m in range(4)]),
]
ALLOWED = dict((k, (w, [v for v, _ in opts])) for k, w, opts in SETTINGS)
READ_ONLY = ["wireless.channel", "wireless.width", "broadcast.link_id", "broadcast.fec_k",
             "broadcast.fec_n", "broadcast.stbc", "broadcast.ldpc", "telemetry.router"]


class Bad(Exception):
    pass


def validate(changes, current=None):
    """changes {key: value} -> the same, or Bad. current: the camera's values (for the
    size x fps check)."""
    out = {}
    for k, v in changes.items():
        v = str(v).strip()
        if k not in ALLOWED:
            raise Bad("%s can't be changed here" % k)
        if v not in ALLOWED[k][1]:
            raise Bad("%s: %s not allowed" % (k, v))
        out[k] = v
    merged = dict(current or {}, **out)
    try:
        w, h = [int(x) for x in merged.get("video0.size", "1280x720").split("x")]
        fps = int(float(merged.get("video0.fps", "30")))
        if w * h * fps > MAX_PIXEL_RATE:
            raise Bad("%dx%d at %d fps is too much for the controller's decoder" % (w, h, fps))
    except ValueError:
        pass
    return out


def get_script():
    lines = ["for k in %s; do echo \"$k=$(cli -g .$k 2>/dev/null)\"; done"
             % " ".join(k for k, w, _ in SETTINGS if w == "m"),
             "for k in %s; do echo \"$k=$(wifibroadcast cli -g .$k 2>/dev/null)\"; done"
             % " ".join([k for k, w, _ in SETTINGS if w == "w"] + READ_ONLY),
             "echo \"temp=$(ipcinfo --temp 2>/dev/null)\"",
             "echo \"firmware=$(sed -n 's/^OPENIPC_VERSION=//p;s/^BUILD_OPTION=//p' /etc/os-release | tr '\\n' ' ')\"",
             "echo END"]
    return "\n".join(lines) + "\n"


def set_script(changes):
    """Shell for the camera. Values are whitelisted (validate), so plain quoting is safe."""
    lines = ["set -e"]
    m = sorted(k for k in changes if ALLOWED[k][0] == "m")
    w = sorted(k for k in changes if ALLOWED[k][0] == "w")
    for k in m:
        lines.append("cli -s .%s '%s'" % (k, changes[k]))
    for k in w:
        lines.append("wifibroadcast cli -s .%s '%s'" % (k, changes[k]))
    if m:
        lines.append("killall -1 majestic")
    lines.append("echo END")
    if w:
        # Restart the radio after this session has closed (it runs over that radio).
        lines.append("(trap '' HUP; sleep 2; wifibroadcast start) </dev/null >/dev/null 2>&1 &")
    return "\n".join(lines) + "\n"


def run(script, timeout=TIMEOUT):
    """(ok, output text or error). Runs script with sh on the camera."""
    if not os.path.exists(DBM):
        return False, "no %s" % DBM
    if not os.path.exists(KEY):
        return False, "no camera key (camera.py --key)"
    try:
        os.makedirs(SSH_HOME)
    except OSError:
        pass
    env = dict(os.environ, HOME=SSH_HOME, USER="root", LOGNAME="root")
    # -yy: no host key check. The tunnel only exists between the two holders of our WFB-NG
    # key pair, and a reflashed camera gets a new host key that would otherwise lock us out.
    # BatchMode: key only, never a password prompt (that would read the script as a password).
    args = [DBM, "dbclient", "-yy", "-o", "BatchMode=yes", "-o", "PasswordAuthentication=no",
            "-i", KEY, "-K", "5", "root@" + HOST, "sh -s"]
    env.pop("DROPBEAR_PASSWORD", None)
    try:
        p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=env, close_fds=True)
    except OSError as e:
        return False, str(e)
    killed = []

    def kill():
        killed.append(1)
        try:
            p.kill()
        except OSError:
            pass
    t = threading.Timer(timeout, kill)
    t.start()
    try:
        out, err = p.communicate(script.encode("ascii"))
    finally:
        t.cancel()
    out = out.decode("utf-8", "replace")
    err = err.decode("utf-8", "replace")
    if killed:
        return False, "camera not answering"
    if "END" not in out.split():
        why = [l for l in err.strip().splitlines() if "nknown own user" not in l]
        return False, (why[-1] if why else "exit %s" % p.returncode)[:120]
    return True, out


def parse(out):
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def get():
    """(ok, {key: value} or error text)"""
    ok, out = run(get_script())
    if not ok:
        return False, out
    d = parse(out)
    for k in ("image.mirror", "image.flip"):      # unset in majestic.yaml = off
        if not d.get(k):
            d[k] = "false"
    return True, d


def set_(changes, current=None):
    """(ok, message)"""
    try:
        ch = validate(changes, current)
    except Bad as e:
        return False, str(e)
    if not ch:
        return True, "nothing changed"
    ok, out = run(set_script(ch))
    if not ok:
        return False, out
    if any(ALLOWED[k][0] == "w" for k in ch):
        return True, "saved: camera radio restarts (video drops a few s)"
    return True, "saved: camera video reloads"


class Job(threading.Thread):
    """get() / set_() off the caller's thread (the menu's loop must keep drawing)."""

    def __init__(self, fn, *args):
        threading.Thread.__init__(self)
        self.daemon = True
        self.fn, self.args, self.result = fn, args, None
        self.start()

    def run(self):
        try:
            self.result = self.fn(*self.args)
        except Exception as e:      # never let the menu's job hang
            self.result = (False, str(e))


def make_key():
    if not os.path.exists(KEY):
        d = os.path.dirname(KEY)
        if not os.path.isdir(d):
            os.makedirs(d)
        subprocess.check_call([DBM, "dropbearkey", "-t", "ed25519", "-f", KEY],
                              stdout=open(os.devnull, "w"))
        os.chmod(KEY, 0o600)
    out = subprocess.Popen([DBM, "dropbearkey", "-y", "-f", KEY], stdout=subprocess.PIPE).communicate()[0]
    for line in out.decode("ascii", "replace").splitlines():
        if line.startswith("ssh-"):
            return line.split()[0] + " " + line.split()[1] + " solo-ng-controller"
    raise Bad("dropbearkey printed no public key")


def main(argv):
    if argv[1:2] == ["--key"]:
        print(make_key())
        return 0
    if argv[1:2] == ["--get"]:
        ok, d = get()
        if not ok:
            sys.stderr.write("camera: %s\n" % d)
            return 1
        for k in sorted(d):
            print("%s=%s" % (k, d[k]))
        return 0
    if argv[1:2] == ["--set"] and len(argv) > 2:
        ch = dict(a.split("=", 1) for a in argv[2:] if "=" in a)
        ok, cur = get()
        ok, msg = set_(ch, cur if ok else None)
        print(msg)
        return 0 if ok else 1
    sys.stderr.write("usage: camera.py --key | --get | --set key=value ...\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
