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
#   camera.py --max-power    full transmit power until the camera restarts (rc_bridge.py runs it
#                            when the vehicle arms and CAM_MAX_POWER_ARMED=1); wfb.yaml unchanged
#   camera.py --sync         camera mode: move the camera to openipc.conf's channel / width /
#                            link ID, then the controller (start-rc.sh runs it)
#
# Video settings (majestic) reload at once (killall -1 majestic: the picture stops for about a
# second). Radio settings (wfb.yaml) restart the camera's wifibroadcast, which drops video and the
# tunnel for a few seconds.

import os
import subprocess
import sys
import threading
import time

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
# The link channel: not on the camera page (changing only one end loses the link). The HDMI
# menu's Ground station page changes it on the camera first, then on the controller.
LINK_CHANNELS = ["36", "40", "44", "48", "149", "153", "157", "161", "165"]
LINK = [("wireless.channel", "w", [(c, c) for c in LINK_CHANNELS]),
        ("wireless.width", "w", [("20", "20 MHz"), ("40", "40 MHz")]),
        ("broadcast.link_id", "w", None)]       # None: a number 0..16777215
ALLOWED = dict((k, (w, opts and [v for v, _ in opts])) for k, w, opts in SETTINGS + LINK)
READ_ONLY = ["broadcast.fec_k",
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
        if ALLOWED[k][1] is None:
            if not v.isdigit() or int(v) > 16777215:
                raise Bad("%s: %s not allowed" % (k, v))
        elif v not in ALLOWED[k][1]:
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
             % " ".join([k for k, w, _ in SETTINGS + LINK if w == "w"] + READ_ONLY),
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


# -- keeping the camera's radio and the controller's together (Jon, 2026-12-14)
#
# LINK_FILE holds the channel / width / link ID the camera is known to be on. In camera
# mode lib.sh starts the controller's radio on those, so the link always comes up. When
# openipc.conf asks for something else (phone page, HDMI menu), sync() moves the camera
# first over the tunnel, records it here and restarts the controller's radio on it.
# Never while the vehicle is armed.

LINK_FILE = BASE + "/etc/camera-link.conf"
RC_STATUS = "/var/run/solo-openipc-rc.status"
CONF = BASE + "/etc/openipc.conf"
LINK_KEYS = [("CAMERA_CHANNEL", "LINK_CHANNEL", "wireless.channel"),
             ("BANDWIDTH", "LINK_BW", "wireless.width"),
             ("LINK_ID", "LINK_LINK_ID", "broadcast.link_id")]


def read_kv(path):
    d = {}
    try:
        for line in open(path):
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"')
    except IOError:
        pass
    return d


def link_wanted(cfg):
    """openipc.conf -> {CAMERA_CHANNEL, BANDWIDTH, LINK_ID} as the controller wants them."""
    return {"CAMERA_CHANNEL": cfg.get("CAMERA_CHANNEL") or cfg.get("CHANNEL", "161"),
            "BANDWIDTH": cfg.get("BANDWIDTH", "HT20"), "LINK_ID": cfg.get("LINK_ID", "7669206")}


def link_running():
    """The values the camera is known to be on, or None (no record yet)."""
    d = read_kv(LINK_FILE)
    if not d.get("LINK_CHANNEL"):
        return None
    return dict((ck, d.get(fk, "")) for ck, fk, _ in LINK_KEYS)


def write_running(vals, keep_list=False):
    tmp = LINK_FILE + ".new"
    f = open(tmp, "w")
    f.write("# The OpenIPC camera's radio as last set (bin/camera.py). Camera mode starts here.\n")
    for ck, fk, _ in LINK_KEYS:
        f.write("%s=%s\n" % (fk, vals[ck]))
    f.close()
    os.rename(tmp, LINK_FILE)
    if not keep_list:
        update_active(vals)


# -- more than one camera (Jon, 2026-12-15)
#
# CAMERAS_FILE lists the cameras this controller knows, each on its own link ID (and channel /
# width), so two can be powered at once without seeing each other. The active one is what
# openipc.conf and LINK_FILE hold. Until a second camera is added there is no file: one camera,
# and the phone page and HDMI menu show no camera choice.

CAMERAS_FILE = BASE + "/etc/cameras.json"
DEFAULT_LINK_ID = 7669206       # OpenIPC's; what cameras come with


def new_link_id(taken=()):
    """A random link ID that isn't OpenIPC's default or one of taken."""
    import random
    r = random.SystemRandom()
    while True:
        n = r.randint(1, 16777215)
        if n != DEFAULT_LINK_ID and str(n) not in [str(t) for t in taken]:
            return n


def cameras():
    """([{name, LINK_ID, CAMERA_CHANNEL, BANDWIDTH}], active index). Without the file: the one
    camera openipc.conf (or LINK_FILE) knows."""
    import json
    try:
        d = json.load(open(CAMERAS_FILE))
        cams = [dict((k, str(c[k])) for k in ("name", "LINK_ID", "CAMERA_CHANNEL", "BANDWIDTH"))
                for c in d["cameras"]]
        act = int(d.get("active", 0))
        if cams and 0 <= act < len(cams):
            return cams, act
    except (IOError, OSError, ValueError, KeyError, TypeError):
        pass
    one = link_running() or link_wanted(read_kv(CONF))
    one["name"] = "Camera 1"
    return [one], 0


def save_cameras(cams, act):
    import json
    tmp = CAMERAS_FILE + ".new"
    f = open(tmp, "w")
    json.dump({"active": act, "cameras": cams}, f, indent=1, sort_keys=True)
    f.close()
    os.rename(tmp, CAMERAS_FILE)


def update_active(vals):
    """The active camera has moved (sync, HDMI menu, the setup): note it in the list."""
    if not os.path.exists(CAMERAS_FILE):
        return
    cams, act = cameras()
    for k in ("LINK_ID", "CAMERA_CHANNEL", "BANDWIDTH"):
        cams[act][k] = str(vals[k])
    save_cameras(cams, act)


def clean_name(name, n):
    name = "".join(c for c in str(name) if c.isalnum() or c in " -_.").strip()[:20]
    return name or "Camera %d" % n


def choose(i):
    """Make camera i the active one. Returns the openipc.conf values for it (the caller writes
    them and restarts the radio). The camera is already on them, so nothing is sent to it."""
    if armed():
        raise Bad("vehicle armed: not switching cameras")
    cams, act = cameras()
    if not 0 <= i < len(cams):
        raise Bad("no camera %d" % (i + 1))
    if i != act:
        if len(cams) > 1:
            save_cameras(cams, i)
        write_running(cams[i], keep_list=True)
    return dict((k, cams[i][k]) for k in ("LINK_ID", "CAMERA_CHANNEL", "BANDWIDTH"))


# Channels for a new camera, best first. Two cameras on one channel share its airtime: both
# powered next to each other, the picture breaks up (Jon, 2026-12-15), so a new camera gets a
# channel no other camera uses, as long as there is one.
ADD_CHANNELS = ["161", "149", "36", "44", "165", "153", "40", "48", "157"]   # far apart first


def free_channel(cams):
    used = [c["CAMERA_CHANNEL"] for c in cams]
    for ch in ADD_CHANNELS:
        if ch not in used:
            return ch
    return used[-1]


def channel_clash(ch):
    """Name of another camera on channel ch or the one next to it (only a warning: with one
    powered at a time it doesn't matter; Jon, 2026-12-15), else None."""
    cams, act = cameras()
    for i, c in enumerate(cams):
        try:
            if i != act and abs(int(c["CAMERA_CHANNEL"]) - int(ch)) <= 4:
                return "%s is on %s" % (c["name"], c["CAMERA_CHANNEL"])
        except ValueError:
            pass
    return None


def add(name, link_id=None):
    """A new camera on its own (random, unless given) link ID and a channel no other camera
    uses, at the active one's width; it becomes the active one. Set the camera up with these (the setup program, or by hand
    from the phone page's air unit settings). Returns its openipc.conf values."""
    if armed():
        raise Bad("vehicle armed: not adding a camera now")
    cams, act = cameras()
    if len(cams) >= 8:
        raise Bad("8 cameras at most")
    taken = [c["LINK_ID"] for c in cams]
    if link_id in (None, ""):
        link_id = new_link_id(taken)
    link_id = str(link_id).strip()
    if not link_id.isdigit() or int(link_id) > 16777215:
        raise Bad("link ID: a number 0..16777215")
    if link_id in taken:
        raise Bad("camera %d already has link ID %s" % (taken.index(link_id) + 1, link_id))
    new = {"BANDWIDTH": cams[act]["BANDWIDTH"], "CAMERA_CHANNEL": free_channel(cams)}
    new.update(name=clean_name(name, len(cams) + 1), LINK_ID=str(int(link_id)))
    cams.append(new)
    save_cameras(cams, len(cams) - 1)
    write_running(new, keep_list=True)
    return dict((k, new[k]) for k in ("LINK_ID", "CAMERA_CHANNEL", "BANDWIDTH"))


def remove(i):
    """Forget camera i (not the active one). Back to one camera: the list file goes."""
    cams, act = cameras()
    if not 0 <= i < len(cams) or len(cams) < 2:
        raise Bad("no camera %d to remove" % (i + 1))
    if i == act:
        raise Bad("switch to another camera first")
    del cams[i]
    act = act - 1 if i < act else act
    if len(cams) == 1:
        os.remove(CAMERAS_FILE)
    else:
        save_cameras(cams, act)


def rename(i, name):
    cams, act = cameras()
    if not 0 <= i < len(cams):
        raise Bad("no camera %d" % (i + 1))
    cams[i]["name"] = clean_name(name, i + 1)
    save_cameras(cams, act)


def link_changes(wanted, running):
    """{camera key: value} that move the camera from running to wanted."""
    out = {}
    for ck, _, camk in LINK_KEYS:
        if running is None or wanted[ck] != running[ck]:
            v = wanted[ck]
            if camk == "wireless.width":
                v = "20" if v == "HT20" else "40"
            out[camk] = v
    return out


def armed():
    try:
        return "veh_armed=1" in open(RC_STATUS).read().split()
    except IOError:
        return False


def log(msg):
    sys.stdout.write("%s camera-link: %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def sync(wait=90.0):
    """Camera mode, after the radio and tunnel start: bring the camera to openipc.conf's
    channel / width / link ID, then the controller. 0 = in sync (or now moved)."""
    wanted = link_wanted(read_kv(CONF))
    running = link_running()
    if running is None:
        write_running(wanted)       # first run: the radio just started on wanted
        log("recorded %s" % wanted)
        return 0
    ch = link_changes(wanted, running)
    if not ch:
        return 0
    log("camera on %s, wanted %s" % (running, wanted))
    end = time.time() + wait
    while True:
        if armed():
            log("vehicle armed: not moving the link now")
            time.sleep(5)
            end = time.time() + wait
            continue
        ok, res = set_(ch)
        if ok:
            break
        if time.time() > end:
            log("camera not moved: %s (still on %s)" % (res, running))
            return 1
        time.sleep(5)
    write_running(wanted)
    log("camera moved: %s; restarting the controller's radio" % res)
    subprocess.call(["sh", BASE + "/settings-mode.sh", "relink"])
    return 0


# The top of SETTINGS' wireless.txpower. wifibroadcast turns it into iw's mBm the same way.
MAX_POWER = 58


def max_power(tries=6):
    """Full power now, not saved: the camera's own setting comes back when it restarts."""
    script = ("p=%d\n"
              "if lsmod | grep -q '^88XXau'; then p=$((p * -100)); else p=$((p * 50)); fi\n"
              "iw dev wlan0 set txpower fixed $p && echo POWER=$p\n"
              "echo END\n") % MAX_POWER
    for i in range(tries):
        ok, out = run(script)
        if ok and "POWER=" in out:
            log("camera at full power (%s)" % parse(out).get("POWER"))
            return 0
        log("full power: %s" % (out if not ok else "iw refused"))
        time.sleep(5)
    return 1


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
    if argv[1:2] == ["--sync"]:
        return sync()
    if argv[1:2] == ["--max-power"]:
        return max_power()
    sys.stderr.write("usage: camera.py --key | --get | --set key=value ... | --sync | --max-power\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
