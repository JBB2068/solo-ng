#!/usr/bin/env python
# /opt/solo-openipc/bin/air_ctl.py  (Solo drone, stock Python 2.7 only)
#
# The Solo's half of the Solo / Solo-NG switch. Started at boot (one line in
# /etc/rc.local, see install-air-boot.sh); runs in both modes.
#
#   stock -> Solo-NG   The controller (solo-ng-mode.sh ng, A + B held) sends
#                      "SOLO-NG ng" to UDP CTL_PORT over the SoloLink Wi-Fi. Only
#                      the controller's address (CTL_FROM) is answered. Reply
#                      "ok", then start-air.sh runs; or "refused armed" /
#                      "refused hot NN" / "refused busy".
#   Solo-NG -> stock   mav_serial.py writes GOSTOCK_FILE when the controller asks
#                      over the radio link (it has already sent the COMMAND_ACK);
#                      we wait a moment for the ACK to get through, then stop-air.sh.
#   fallback           in Solo-NG mode with no valid uplink frame for FALLBACK_S
#                      and the vehicle disarmed: stop-air.sh (back to stock).
#   heat guard         in Solo-NG mode at HOT_STOP_C or more, disarmed: stop-air.sh.
#                      The i.MX6 shuts itself down at 100 C (bench 2026-12-04).
#
#   start crashed      start-air.sh ended with an error after it had begun to switch
#                      (bench 2026-12-10: SIGSEGV after "init 3"): stop-air.sh at once.
#   video watchdog     in Solo-NG mode, disarmed: the encoder runs but wfb_tx-video has
#                      had no input for VIDEO_STALL_S: end it (SIGINT, then SIGKILL) and
#                      keep_running starts a new one. At most VIDEO_STALL_MAX times per
#                      switch, since no camera on HDMI looks the same.
#
# stop-air.sh itself refuses while the vehicle is (last known) armed, so nothing
# here can cut the stick link in flight.
#
# Settings from the controller's phone page (web/settings_server.py), stock mode only:
#   "SOLO-NG get"          -> "SOLO-NG conf {json}": the link settings below, the
#                             drone.key md5, temperature, armed, mode
#   "SOLO-NG set {json}"   -> "SOLO-NG set ok" / "SOLO-NG set refused <why>"; writes
#                             only whitelisted keys of etc/air.conf (backup air.conf.bak-web)
#   "SOLO-NG key <base64>" -> "SOLO-NG key ok <md5>": a new keys/drone.key (64 bytes;
#                             the old one is kept in keys/old-<time>/)
#   "SOLO-NG ng CH ID MD5" -> as "SOLO-NG ng", but refused when the controller's
#                             channel, link_id or drone.key md5 differ from ours ("-" = skip)
# Refused while armed or in Solo-NG mode. Values only take effect at the next
# start-air.sh, i.e. the next switch to Solo-NG.

import base64
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

CONF = "/opt/solo-openipc/etc/air.conf"
BASE = "/opt/solo-openipc"
KEYDIR = BASE + "/keys"
AIR_RUN = "/var/run/solo-openipc-air.run"
AIR_STOPPED = "/var/run/solo-openipc-air.stopped"   # written last by stop-air.sh
AIR_STATUS = "/var/run/solo-openipc-air.status"
GOSTOCK_FILE = "/var/run/solo-openipc-air.gostock"
UPLINK_FILE = "/var/run/solo-openipc-air.uplink"
TEMP_FILE = "/sys/class/thermal/thermal_zone0/temp"
RUNLEVEL_FILE = "/var/run/solo-openipc-runlevel"    # start-air.sh writes it just before "init 3"
ENCODER_PID = "/var/run/solo-openipc-gst-video.child"

DEFAULTS = {"CTL_PORT": "5710", "CTL_FROM": "10.1.1.1", "SWITCH_FALLBACK_S": "45",
            "HOT_STOP_C": "96", "HOT_START_C": "93", "LOG_DIR": "/log/solo-openipc",
            "VIDEO": "1", "VIDEO_STALL_S": "12", "VIDEO_STALL_MAX": "3"}


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def load_conf():
    cfg = dict(DEFAULTS)
    try:
        for line in open(CONF):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.split("#", 1)[0].strip().strip('"').strip("'")
                cfg[k.strip()] = v
    except IOError:
        pass
    return cfg


def temp_c():
    try:
        return int(open(TEMP_FILE).read().strip()) / 1000.0
    except (IOError, ValueError):
        return None


def armed():
    try:
        return "veh_armed=1" in open(AIR_STATUS).read().split()
    except IOError:
        return False


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def run(args):
    """Run a script and wait; returns its exit code."""
    devnull = open(os.devnull, "w")
    try:
        return subprocess.call(args, stdout=devnull, stderr=devnull, close_fds=True)
    finally:
        devnull.close()


def stop_air(why):
    log("%s: stop-air.sh" % why)
    rc = run(["sh", BASE + "/stop-air.sh"])
    log("stop-air.sh exited %d" % rc)
    return rc == 0


def video_idle(path, seconds, now):
    """True if wfb_tx-video is logging but got no input packet for `seconds` (one PKT line
    per second: "<ms> PKT <fec_timeouts>:<packets in>:...")."""
    if now - mtime(path) > 5:
        return False            # not running: nothing to conclude
    try:
        f = open(path)
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 200 * int(seconds + 2)))
        lines = f.read().split("\n")[1:]
        f.close()
    except IOError:
        return False
    counts = []
    last = None
    for line in lines:
        p = line.split()
        if len(p) == 3 and p[1] == "PKT":
            try:
                ms = int(p[0])
                n = int(p[2].split(":")[1])
            except (ValueError, IndexError):
                continue
            if last is not None and (ms < last or ms - last > 5000):
                counts = []     # an earlier run
            last = ms
            counts.append(n)
    n = int(seconds)
    return len(counts) >= n and not any(counts[-n:])


class VideoWatch(object):
    """Restart an encoder that hangs (bench 2026-12-10). Call tick() about once a second,
    only in Solo-NG mode while disarmed."""

    def __init__(self, cfg):
        self.log_path = cfg["LOG_DIR"] + "/wfb_tx-video.log"
        self.stall_s = float(cfg["VIDEO_STALL_S"] or 0)
        self.left = int(cfg["VIDEO_STALL_MAX"] or 0)
        self.on = cfg["VIDEO"] == "1" and self.stall_s > 0
        self.pid = None
        self.since = 0.0
        self.kill_t = None

    def tick(self, now):
        if not self.on:
            return
        try:
            pid = int(open(ENCODER_PID).read().strip())
            if open("/proc/%d/comm" % pid).read().strip()[:10] != "gst-launch":
                return
        except (IOError, ValueError):
            return
        if pid != self.pid:
            self.pid, self.since, self.kill_t = pid, now, None
            return
        if self.kill_t is not None:
            if now >= self.kill_t:
                log("video watchdog: encoder %d ignored SIGINT, SIGKILL" % pid)
                self.kill_t = now + 10
                self.signal(pid, signal.SIGKILL)
            return
        if self.left <= 0 or now - self.since < self.stall_s + 3:
            return
        if video_idle(self.log_path, self.stall_s, now):
            self.left -= 1
            log("video watchdog: no video from encoder %d for %.0f s, restarting it (%d tries left)"
                % (pid, self.stall_s, self.left))
            self.kill_t = now + 4
            self.signal(pid, signal.SIGINT)

    def signal(self, pid, sig):
        try:
            os.kill(pid, sig)
        except OSError:
            pass


# ------------------------------------------------------------ settings (stock mode)

CHANNELS = [str(c) for c in range(1, 14)] + ["36", "40", "44", "48", "149", "153", "157",
                                              "161", "165"]


class Bad(Exception):
    pass


def as_int(v, lo, hi, name):
    try:
        n = int(str(v).strip())
    except ValueError:
        raise Bad("%s not a number" % name)
    if n < lo or n > hi:
        raise Bad("%s must be %d..%d" % (name, lo, hi))
    return str(n)


def pick(v, allowed, name):
    v = str(v)
    if v not in allowed:
        raise Bad("%s must be one of %s" % (name, " ".join(allowed)))
    return v


# What the controller's page may change in air.conf, and how each value is checked.
# Values end up shell-sourced by start-air.sh, so only digits / fixed words pass.
SETTABLE = {
    "CHANNEL": lambda v: pick(v, CHANNELS, "CHANNEL"),
    "BANDWIDTH": lambda v: pick(v, ["HT20", "HT40+", "HT40-"], "BANDWIDTH"),
    "LINK_ID": lambda v: as_int(v, 0, 16777215, "LINK_ID"),
    "INJECT_RATE": lambda v: "" if str(v) == "" else pick(v, ["6", "9", "12", "18", "24", "36", "48", "54"], "INJECT_RATE"),
    "TXPOWER_MBM": lambda v: "" if str(v) == "" else as_int(v, 0, 3000, "TXPOWER_MBM"),
    "VIDEO": lambda v: pick(v, ["0", "1"], "VIDEO"),
    "VIDEO_BITRATE": lambda v: as_int(v, 500000, 12000000, "VIDEO_BITRATE"),
    "VIDEO_GOP": lambda v: as_int(v, 5, 120, "VIDEO_GOP"),
    "VIDEO_FEC_K": lambda v: as_int(v, 1, 32, "VIDEO_FEC_K"),
    "VIDEO_FEC_N": lambda v: as_int(v, 1, 32, "VIDEO_FEC_N"),
    "VIDEO_TX_RCVBUF": lambda v: as_int(v, 0, 4194304, "VIDEO_TX_RCVBUF"),
}


def key_path(cfg):
    return cfg.get("KEY") or KEYDIR + "/drone.key"


def key_md5(cfg):
    try:
        return hashlib.md5(open(key_path(cfg), "rb").read()).hexdigest()
    except IOError:
        return ""


def conf_reply(cfg):
    return {"conf": dict((k, cfg.get(k, "")) for k in SETTABLE),
            "key_md5": key_md5(cfg), "temp_c": temp_c(), "armed": armed(),
            "mode": "ng" if os.path.exists(AIR_RUN) else "stock"}


def write_conf(changes):
    """Replace KEY=value lines in place (keeping trailing comments); append new keys."""
    lines = open(CONF).read().split("\n")
    done = set()
    pat = re.compile(r'^([A-Z_][A-Z0-9_]*)=("[^"]*"|\'[^\']*\'|[^\s#]*)(.*)$')
    for i, line in enumerate(lines):
        m = pat.match(line)
        if m and m.group(1) in changes:
            k = m.group(1)
            v = changes[k]
            lines[i] = "%s=%s%s" % (k, v if v else '""', m.group(3))
            done.add(k)
    for k in sorted(changes):
        if k not in done:
            lines.append("%s=%s" % (k, changes[k] or '""'))
    shutil.copy2(CONF, CONF + ".bak-web")
    tmp = CONF + ".tmp"
    f = open(tmp, "w")
    f.write("\n".join(lines))
    f.flush()
    os.fsync(f.fileno())
    f.close()
    os.rename(tmp, CONF)


def busy():
    """Why settings can't change now, or None."""
    if armed():
        return "armed"
    if os.path.exists(AIR_RUN):
        return "in Solo-NG mode"
    return None


def handle_set(arg):
    why = busy()
    if why:
        return "set refused " + why
    try:
        d = json.loads(arg)
        if not isinstance(d, dict) or not d:
            raise Bad("nothing to set")
        changes = {}
        for k, v in d.items():
            k = str(k)
            if k not in SETTABLE:
                raise Bad("unknown setting %s" % k)
            changes[k] = SETTABLE[k](v)
        cfg = load_conf()
        fk = int(changes.get("VIDEO_FEC_K", cfg.get("VIDEO_FEC_K", "1")) or 1)
        fn = int(changes.get("VIDEO_FEC_N", cfg.get("VIDEO_FEC_N", "1")) or 1)
        if fk > fn:
            raise Bad("VIDEO_FEC_K must not be larger than VIDEO_FEC_N")
    except Bad, e:
        return "set refused %s" % e
    except ValueError:
        return "set refused bad json"
    write_conf(changes)
    log("settings from the controller: %s" % ", ".join("%s=%s" % kv for kv in sorted(changes.items())))
    return "set ok"


def handle_key(arg):
    why = busy()
    if why:
        return "key refused " + why
    try:
        data = base64.b64decode(arg.strip())
    except TypeError:
        return "key refused bad base64"
    if len(data) != 64:
        return "key refused a wfb-ng key is 64 bytes, got %d" % len(data)
    cfg = load_conf()
    p = key_path(cfg)
    if os.path.isfile(p):
        if open(p, "rb").read() == data:
            return "key ok " + hashlib.md5(data).hexdigest()
        old = os.path.join(KEYDIR, "old-" + time.strftime("%Y%m%d-%H%M%S"))
        if not os.path.isdir(old):
            os.makedirs(old)
        shutil.copy2(p, os.path.join(old, os.path.basename(p)))
    f = open(p + ".tmp", "wb")
    f.write(data)
    f.flush()
    os.fsync(f.fileno())
    f.close()
    os.chmod(p + ".tmp", 0600)
    os.rename(p + ".tmp", p)
    log("new drone.key from the controller (md5 %s)" % hashlib.md5(data).hexdigest())
    return "key ok " + hashlib.md5(data).hexdigest()


def link_mismatch(fields):
    """fields = [CHANNEL, LINK_ID, drone.key md5] from the controller ("-" = skip)."""
    cfg = load_conf()
    ours = [cfg.get("CHANNEL", ""), cfg.get("LINK_ID", ""), key_md5(cfg)]
    names = ["channel", "link_id", "drone.key"]
    bad = []
    for name, theirs, mine in zip(names, fields, ours):
        if theirs != "-" and theirs != mine:
            bad.append(name)
    return bad


def main():
    cfg = load_conf()
    port = int(cfg["CTL_PORT"])
    allowed = cfg["CTL_FROM"]
    fallback_s = float(cfg["SWITCH_FALLBACK_S"] or 0)
    hot_stop = float(cfg["HOT_STOP_C"])
    hot_start = float(cfg["HOT_START_C"])

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", port))
    sock.settimeout(1.0)
    log("air_ctl up: udp %d (from %s), fallback %.0f s, heat stop %.0f C, start below %.0f C"
        % (port, allowed, fallback_s, hot_stop, hot_start))
    starter = None          # start-air.sh Popen
    retry_t = 0.0           # next stop-air.sh attempt after a refusal
    last_ans, last_t = "", 0.0
    stopping = False        # a stop is in progress until stop-air.sh writes AIR_STOPPED
    stop_why = ""
    watch = None            # VideoWatch while in Solo-NG mode

    while True:
        try:
            d, a = sock.recvfrom(2048)
        except socket.timeout:
            d, a = None, None
        except socket.error, e:
            log("recv: %s" % e)
            d, a = None, None
        now = time.time()
        if starter is not None and starter.poll() is not None:
            rc = starter.returncode
            log("start-air.sh exited %d" % rc)
            starter = None
            # Died half-way: the runlevel (and maybe the Wi-Fi card) is already changed.
            # A refusal or a failure it cleaned up itself leaves neither file.
            if rc != 0 and (os.path.exists(RUNLEVEL_FILE) or os.path.exists(AIR_RUN)):
                try:
                    os.remove(AIR_STOPPED)      # left from the previous switch
                except OSError:
                    pass
                stopping, stop_why, retry_t = True, "start-air.sh failed", 0.0

        if d is not None:
            if a[0] != allowed or not d.startswith("SOLO-NG "):
                log("ignored %r from %s" % (d[:32], a[0]))
            elif d.strip() == "SOLO-NG get":
                sock.sendto("SOLO-NG conf " + json.dumps(conf_reply(load_conf())), a)
            elif d.startswith("SOLO-NG set "):
                ans = handle_set(d[12:])
                sock.sendto("SOLO-NG " + ans, a)
            elif d.startswith("SOLO-NG key "):
                ans = handle_key(d[12:])
                log("controller sent drone.key: %s" % ans)
                sock.sendto("SOLO-NG " + ans, a)
            elif d.split()[:2] == ["SOLO-NG", "ng"]:
                t = temp_c()
                fields = d.split()[2:5]
                bad = link_mismatch(fields) if len(fields) == 3 else []
                if os.path.exists(AIR_RUN) or starter is not None:
                    ans = "ok already"
                elif now - last_t < 5.0:
                    ans = last_ans      # a repeat of the request we just answered
                elif bad:
                    ans = "refused mismatch " + ",".join(bad)
                elif t is not None and t >= hot_start:
                    ans = "refused hot %.0f" % t
                else:
                    # start-air.sh --check: reads the FC heartbeat (~1-5 s)
                    rc = run(["sh", BASE + "/start-air.sh", "--check"])
                    ans = "ok" if rc == 0 else "refused armed"
                log("controller asks for Solo-NG: %s" % ans)
                last_ans, last_t = ans, time.time()
                for i in range(3):
                    sock.sendto("SOLO-NG " + ans, a)
                if ans == "ok":
                    # Let the answer get out before the card leaves the AP.
                    time.sleep(1.0)
                    devnull = open(os.devnull, "w")
                    starter = subprocess.Popen(["sh", BASE + "/start-air.sh"], stdout=devnull,
                                               stderr=devnull, close_fds=True)
                    devnull.close()
                    log("start-air.sh started")
            continue

        if now < retry_t or armed():
            continue
        if stopping and not os.path.exists(AIR_STOPPED):
            # A stop-air.sh run died part-way (bash SIGSEGV / malloc abort on the
            # bench, 2026-12-04) after removing AIR_RUN: run it again until it
            # writes AIR_STOPPED, or the Solo stays off the SoloLink Wi-Fi.
            ok = stop_air(stop_why or "previous stop-air.sh did not finish")
            stop_why = ""
            if ok:
                stopping = False
            else:
                retry_t = time.time() + 5
            continue
        stopping = False
        if not os.path.exists(AIR_RUN) or starter is not None:
            watch = None
            if os.path.exists(GOSTOCK_FILE) and not os.path.exists(AIR_RUN):
                os.remove(GOSTOCK_FILE)
            continue
        why = None
        if os.path.exists(GOSTOCK_FILE):
            time.sleep(2.0)     # let the COMMAND_ACK reach the controller
            why = "controller asked for stock"
        else:
            quiet = now - max(mtime(UPLINK_FILE), mtime(AIR_RUN))
            t = temp_c()
            if fallback_s > 0 and quiet > fallback_s:
                why = "no uplink for %.0f s" % quiet
            elif t is not None and t >= hot_stop:
                why = "heat guard %.1f C" % t
        if not why:
            if watch is None:
                watch = VideoWatch(load_conf())
            watch.tick(now)
        if why:
            stopping = True
            if stop_air(why):
                stopping = False
                try:
                    os.remove(GOSTOCK_FILE)
                except OSError:
                    pass
            else:
                retry_t = time.time() + 5


if __name__ == "__main__":
    main()
