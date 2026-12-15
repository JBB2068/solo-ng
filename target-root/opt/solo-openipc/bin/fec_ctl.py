#!/usr/bin/env python
# /opt/solo-openipc/bin/fec_ctl.py  (stock Python 2.7 on the controller; also runs under Python 3)
#
# Video link control for the OpenIPC camera (camera mode only). See docs/video-fec.md.
#
#   VIDEO_FEC=auto   adaptive FEC: the controller watches how many video packets its wfb_rx had
#                    to rebuild (FEC) or lost each second and steps the camera's video FEC through
#                    FEC_LEVELS (default 8/9 8/10 8/12 8/14), starting at FEC_START.
#   VIDEO_FEC=alink  OpenIPC adaptive link: the camera's own alink_drone changes video bitrate,
#                    radio rate (MCS) and FEC from a link score 1000-2000 that the controller
#                    sends it 5 times a second (this file is the ground half, a Python 2.7 port
#                    of OpenIPC's alink_gs). Profiles: ALINK_PROFILES below, written to the
#                    camera's /etc/txprofiles.conf (original kept as *.bak-solo-ng).
#   VIDEO_FEC=8/12   fixed: the camera is held at that k/n (alink off).
#
# How it reaches the camera: one long SSH session over the IP tunnel (camera 10.5.0.10, the
# same dbclient and key as bin/camera.py). The camera side is a small shell loop passed as the
# SSH command (nothing new is installed on the camera; alink_drone is part of OpenIPC's firmware).
# It first turns alink_drone on or off to match the mode, then reads "k n" lines (or "ping" in
# alink mode) every 2 s and applies them with OpenIPC's wfb_tx control port (wfb_tx -C 8000,
# wfb_tx_cmd 8000 set_fec). If nothing arrives for 10 s (link or controller gone) the camera goes
# back to its own wfb.yaml FEC; in alink mode alink_drone drops to its lowest profile by itself
# when the scores stop.
#
# Never touches the stick uplink (its own wfb_tx on the controller), and never blocks the RC
# bridge: this is a separate, low-priority process (start-rc.sh starts it, stop-rc.sh stops it).
# Settings are re-read when openipc.conf changes, so a change from the phone page or HDMI menu
# takes effect within a second or two without a restart.
#
# Status: /var/run/solo-openipc-fec (key=value) for the phone page and HDMI menu, and
# "fecr=k/n" once a second on OSD_EXTRAS_PORT for the HDMI OSD.

from __future__ import print_function

import errno
import os
import random
import select
import socket
import struct
import subprocess
import sys
import time

BASE = "/opt/solo-openipc"
CONF = BASE + "/etc/openipc.conf"
DBM = BASE + "/bin/dropbearmulti"
KEY = BASE + "/keys/camera_ed25519"
SSH_HOME = BASE + "/etc/camera-ssh"
HOST = "10.5.0.10"
CAMERA_FLAG = "/var/run/solo-openipc-camera"
SETTINGS_FLAG = "/var/run/solo-openipc-settings"
STATUS = "/var/run/solo-openipc-fec"

DEFAULTS = {
    "VIDEO_FEC": "auto",
    "FEC_LEVELS": "8/9 8/10 8/12 8/14",
    "FEC_START": "8/12",
    "LOG_DIR": "/log/solo-openipc",
    "OSD_EXTRAS_PORT": "14591",
}

SEND_S = 2.0            # resend the wanted k/n this often (camera keepalive)
QUIET_KILL_S = 15.0     # no line from the camera this long: drop the session, start a new one
RETRY_S = 5.0           # wait between session attempts

# alink: score -> camera profile. Same columns as OpenIPC's txprofiles.conf:
#   <range> <gi> <mcs> <fecK> <fecN> <bitrate kbps> <gop s> <Pwr> <roiQP> <bandwidth> <qpDelta>
# Kept inside what the controller decodes well (i.MX6 VPU, tested to 12 Mbps; the latency tuning
# used 2.5 Mbps 720p), long guard interval only, keyframe every second as the camera page's
# default. Pwr is not used: alink.conf allow_set_power=0 keeps the camera page's TX power.
ALINK_PROFILES = """# Solo-NG controller profiles (bin/fec_ctl.py). Original: /etc/txprofiles.conf.bak-solo-ng
# <ra - nge> <gi> <mcs> <fecK> <fecN> <bitrate> <gop> <Pwr> <roiQP> <bandwidth> <qpDelta>
999  -  999  long 0 2 3    1000 1 30 0,0,0,0 20 -12
1000 - 1050  long 0 4 6    1500 1 30 0,0,0,0 20 -12
1051 - 1150  long 1 6 9    2500 1 30 0,0,0,0 20 -12
1151 - 1300  long 1 8 12   3500 1 30 0,0,0,0 20 -12
1301 - 1500  long 2 8 12   5000 1 30 0,0,0,0 20 -12
1501 - 1700  long 3 8 12   6500 1 30 0,0,0,0 20 -12
1701 - 2001  long 3 8 11   8000 1 30 0,0,0,0 20 -12
"""
ALINK_PORT = 9999
ALINK_SEND_S = 0.2      # alink_drone falls back to its lowest profile after 1 s without a score
ALINK_HOLD_S = 1.6      # keep repeating the last score this long after the last stats line
# OpenIPC alink_gs.conf defaults (2025): weights 0.5 / 0.5, SNR 12..38 dB, RSSI -80..-30 dBm
SNR_MIN, SNR_MAX = 12.0, 38.0
RSSI_MIN, RSSI_MAX = -80.0, -30.0
IDR_MESSAGES = 20       # a keyframe request code rides on this many scores

# The camera side. Passed as the SSH command (not on stdin, so stdin carries only "k n" / "ping"
# lines). No single quotes: dropbear runs it with the login shell's -c. @MODE@ and @PROFILES@ are
# filled in by camera_script().
CAMERA_SCRIPT = r"""trap "" HUP PIPE
MODE=@MODE@
command -v wfb_tx_cmd >/dev/null 2>&1 || { echo "ERR no wfb_tx_cmd on the camera"; exit 1; }
y() { wifibroadcast cli -g .$1 2>/dev/null; }
dk=$(y broadcast.fec_k); dn=$(y broadcast.fec_n)
case "$dk$dn" in ""|*[!0-9]*) dk=8; dn=12;; esac
alink_running() { pidof alink_drone >/dev/null 2>&1 || ps | grep -q "[a]link_drone"; }
alink_off() {
  if alink_running || [ -e /tmp/solo-ng-alink ]; then
    killall alink_drone 2>/dev/null; rm -f /tmp/solo-ng-alink
    m=$(y broadcast.mcs_index); s=$(y broadcast.stbc); l=$(y broadcast.ldpc); w=$(y wireless.width)
    wfb_tx_cmd 8000 set_radio -B ${w:-20} -G long -S ${s:-0} -L ${l:-0} -M ${m:-1} >/dev/null 2>&1
    wfb_tx_cmd 8000 set_fec -k $dk -n $dn >/dev/null 2>&1
    killall -1 majestic 2>/dev/null
    echo "ALINK off (camera back to its own bitrate, MCS and FEC)"
  fi
}
alink_on() {
  command -v alink_drone >/dev/null 2>&1 || { echo "ERR no alink_drone on the camera"; return 1; }
  for f in /etc/alink.conf /etc/txprofiles.conf; do
    [ -f $f ] && [ ! -f $f.bak-solo-ng ] && cp $f $f.bak-solo-ng
  done
  [ -f /etc/alink.conf ] && sed -i -e "s/^allow_set_power=.*/allow_set_power=0/" \
    -e "s/^get_card_info_from_yaml=.*/get_card_info_from_yaml=1/" -e "s/^osd_level=.*/osd_level=0/" /etc/alink.conf
  if grep -q qpDelta /etc/txprofiles.conf.bak-solo-ng 2>/dev/null; then
    printf "%s\n" @PROFILES@ > /etc/txprofiles.conf.new && mv /etc/txprofiles.conf.new /etc/txprofiles.conf
  else
    echo "ERR camera txprofiles.conf has another layout: left as it is"
  fi
  if ! alink_running; then
    (alink_drone </dev/null >/dev/null 2>&1 &)
    echo "ALINK on (alink_drone started)"
  fi
  touch /tmp/solo-ng-alink
}
if [ "$MODE" = alink ]; then alink_on; else alink_off; fi
echo "HELLO $dk/$dn"
while read -t 10 k n; do
  cur=$(wfb_tx_cmd 8000 get_fec 2>&1 | tr "\n" " ")
  if [ "$MODE" = alink ]; then
    mcs=$(wfb_tx_cmd 8000 get_radio 2>/dev/null | sed -n "s/^mcs_index=//p")
    kk=${cur#k=}; kk=${kk%% *}; nn=${cur#*n=}; nn=${nn%% *}
    alink_running || echo "ERR alink_drone is not running"
    echo "OK $kk/$nn mcs$mcs"
    continue
  fi
  case "$k$n" in ""|*[!0-9]*) continue;; esac
  if [ "$cur" = "k=$k n=$n " ]; then
    echo "OK $k/$n"
  elif wfb_tx_cmd 8000 set_fec -k $k -n $n >/dev/null 2>&1; then
    echo "SET $k/$n"
  else
    echo "ERR set_fec $k/$n failed ($cur)"
  fi
done
if [ "$MODE" != alink ]; then
  wfb_tx_cmd 8000 set_fec -k $dk -n $dn >/dev/null 2>&1
  echo "BYE $dk/$dn"
fi
"""


def camera_script(mode):
    lines = [l for l in ALINK_PROFILES.strip().split("\n")]
    # printf "%s\n" "line" "line" ...: each profile line as a double-quoted word (no " $ ` \ in them)
    words = " ".join('"%s"' % l for l in lines)
    return CAMERA_SCRIPT.replace("@MODE@", "alink" if mode == "alink" else "fec").replace("@PROFILES@", words)


def log(msg):
    sys.stdout.write("%s fec_ctl: %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def load_conf(path):
    cfg = dict(DEFAULTS)
    try:
        for line in open(path):
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"')
    except IOError:
        pass
    return cfg


def parse_kn(item):
    k, n = item.split("/")
    k, n = int(k), int(n)
    if not (1 <= k <= 32 and k <= n <= 2 * k):
        raise ValueError("bad FEC %r" % item)
    return (k, n)


def parse_levels(text):
    out = sorted(set(parse_kn(x) for x in text.split()), key=lambda kn: float(kn[1]) / kn[0])
    if not out:
        raise ValueError("FEC_LEVELS is empty")
    return out


def read_wfb_block(path, last_ts):
    """Newest complete stats block of a wfb_rx -l log, if newer than last_ts:
    {"ts", "all", "dec_ok", "fec", "lost", "ants": [(rssi_avg, snr_avg)], "kn": (k, n) or None}."""
    try:
        f = open(path)
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 4000))
        lines = f.read().split("\n")[:-1]     # the last piece may be half-written
        f.close()
    except (IOError, OSError):
        return None
    kn = None
    for line in lines:
        c = line.split("\t")
        if len(c) >= 3 and c[1] == "SESSION":
            v = c[2].split(":")
            try:
                kn = (int(v[2]), int(v[3]))
            except (ValueError, IndexError):
                pass
    for i in range(len(lines) - 1, -1, -1):
        c = lines[i].split("\t")
        if len(c) >= 3 and c[1] == "PKT":
            if c[0] == last_ts:
                return None
            v = c[2].split(":")
            try:
                out = {"ts": c[0], "all": int(v[0]), "dec_ok": int(v[3]), "fec": int(v[4]),
                       "lost": int(v[5]), "ants": [], "kn": kn}
            except (ValueError, IndexError):
                return None
            # wfb_rx writes a block's RX_ANT lines just before its PKT line, same timestamp:
            # ts RX_ANT freq:mcs:bw ant count:rssi_min:rssi_avg:rssi_max:snr_min:snr_avg:snr_max
            for j in range(i - 1, -1, -1):
                a = lines[j].split("\t")
                if len(a) < 5 or a[0] != c[0] or a[1] != "RX_ANT":
                    break
                w = a[4].split(":")
                try:
                    out["ants"].append((int(w[2]), int(w[5]) if len(w) > 5 else 0))
                except (ValueError, IndexError):
                    pass
            return out
    return None


class AlinkScore(object):
    """The ground half of OpenIPC adaptive-link (alink_gs, 2025 defaults: penalty and FEC
    increase off). Score 1000-2000 from the best antenna's RSSI and SNR; a keyframe request
    code when packets were lost or video just started."""

    def __init__(self):
        self.msg = None
        self.msg_t = 0.0
        self.idr = None
        self.idr_left = 0
        self.video = False
        self.score = None

    def update(self, now, b):
        if b["all"] == 0:
            self.video = False
            return
        if not self.video or b["lost"] > 0:
            self.idr = "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(4))
            self.idr_left = IDR_MESSAGES
        self.video = True
        ants = b["ants"] or [(-101, 0)]
        rssi = max(a[0] for a in ants)
        snr = max(a[1] for a in ants)
        rssi_n = max(0.0, min(1.0, (rssi - RSSI_MIN) / (RSSI_MAX - RSSI_MIN)))
        if snr > 0:
            snr_n = max(0.0, min(1.0, (snr - SNR_MIN) / (SNR_MAX - SNR_MIN)))
            norm = 0.5 * snr_n + 0.5 * rssi_n
        else:
            norm = rssi_n          # card reports no SNR: RSSI only
        self.score = int(1000 + norm * 1000)
        self.msg = "%d:%d:%d:%d:%d:%d:%d:%d:0:0" % (int(now), self.score, self.score, b["fec"], b["lost"],
                                                   rssi, snr, len(b["ants"]))
        self.msg_t = now

    def packet(self, now):
        """The next UDP payload, or None (no fresh score: let the camera fall back)."""
        if self.msg is None or now - self.msg_t > ALINK_HOLD_S:
            return None
        m = self.msg
        if self.idr and self.idr_left > 0:
            m += ":" + self.idr
            self.idr_left -= 1
        b = m.encode("ascii")
        return struct.pack("!I", len(b)) + b


# ---------------------------------------------------------------- adaptive FEC

class FecAdapter(object):
    """Picks the video FEC level from the last seconds of wfb_rx counts.
    Per second: rate = rebuilt / received data packets; redundancy of k/n is (n-k)/k.
      up one level   rate > UP x this level's redundancy
      up to >= start any lost packet
      down one level DOWN_S s in a row with rate < DOWN x the LOWER level's
                     redundancy, nothing lost and video flowing; never within
                     HOLD_S of a step up
      start level    no video for 3 s (the camera also goes back by itself)
    DOWN < UP, so a level it steps down to doesn't step straight back up.
    With 8/9 8/10 8/12 8/14: 8/12 -> 8/10 below 5% rebuilt, 8/10 -> 8/12 above 10%,
    8/10 -> 8/9 below 2.5%, 8/9 -> 8/10 above 5%, 8/12 -> 8/14 above 20%.
    (Same rules as the 2026-12-04 Solo version, commit a345cf9.)
    """
    UP = 0.4
    DOWN = 0.2
    DOWN_S = 10
    HOLD_S = 20.0
    SETTLE_S = 2.5          # after a change, the next 2 s of counts are skipped

    def __init__(self, levels, start):
        self.levels = levels
        if start not in levels:
            levels.append(start)
            levels.sort(key=lambda kn: float(kn[1]) / kn[0])
        self.start = levels.index(start)
        self.i = self.start
        self.good = 0
        self.hold_until = 0.0
        self.settle_until = 0.0
        self.quiet = 0

    def red(self, i):
        k, n = self.levels[i]
        return float(n - k) / k

    def update(self, now, all_, dec_ok, fec, lost):
        """One second of counts. Returns a reason string when the level changed."""
        old = self.i
        why = None
        if dec_ok + lost < 20:
            self.quiet += 1
            self.good = 0
            if self.quiet >= 3 and self.i != self.start:
                self.i = self.start
                why = "no video"
            return why
        self.quiet = 0
        if now < self.settle_until:
            # wfb_tx starts a new FEC session on every change; a few packets around
            # the switch can show as lost. Don't let that bounce the level back up.
            return None
        rate = float(fec) / max(1, dec_ok)
        if lost > 0:
            self.i = min(len(self.levels) - 1, max(self.i + 1, self.start))
            why = "%d lost" % lost
        elif rate > self.red(self.i) * self.UP:
            self.i = min(len(self.levels) - 1, self.i + 1)
            why = "%.1f%% rebuilt" % (rate * 100)
        if self.i != old:
            self.good = 0
            self.hold_until = now + self.HOLD_S
            self.settle_until = now + self.SETTLE_S
            return why
        if self.i > 0 and rate < self.red(self.i - 1) * self.DOWN:
            self.good += 1
        else:
            self.good = 0
        if self.good >= self.DOWN_S and now >= self.hold_until:
            self.i -= 1
            self.good = 0
            self.settle_until = now + self.SETTLE_S
            return "%.1f%% rebuilt for %d s" % (rate * 100, self.DOWN_S)
        return None

    def kn(self):
        return self.levels[self.i]


# ---------------------------------------------------------------- camera session

class CameraSession(object):
    """The long SSH session to the camera's loop."""

    def __init__(self):
        self.p = None
        self.mode = None
        self.buf = b""
        self.last_line_t = 0.0
        self.next_try = 0.0
        self.cam_kn = None          # what the camera last reported it runs ("8/12" or "8/12 mcs2")
        self.cam_default = None     # the camera's own wfb.yaml k/n
        self.err = ""

    def alive(self):
        return self.p is not None and self.p.poll() is None

    def start(self, now, mode):
        self.next_try = now + RETRY_S
        if not (os.path.exists(DBM) and os.path.exists(KEY)):
            self.err = "no camera key or dbclient"
            return
        try:
            os.makedirs(SSH_HOME)
        except OSError:
            pass
        env = dict(os.environ, HOME=SSH_HOME, USER="root", LOGNAME="root")
        env.pop("DROPBEAR_PASSWORD", None)
        # Same options as camera.py (-yy: no host key check, key only, never a password prompt).
        args = [DBM, "dbclient", "-yy", "-o", "BatchMode=yes", "-o", "PasswordAuthentication=no",
                "-i", KEY, "-K", "5", "root@" + HOST, camera_script(mode)]
        try:
            devnull = open(os.devnull, "w")
            self.p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=devnull, env=env, close_fds=True)
            devnull.close()
        except OSError as e:
            self.err = str(e)
            self.p = None
            return
        self.mode = mode
        self.buf = b""
        self.last_line_t = now
        log("camera session started (%s, pid %d)" % (mode, self.p.pid))

    def stop(self, why=""):
        if self.p is not None:
            if why:
                log("camera session closed: %s" % why)
            try:
                self.p.stdin.close()
            except (IOError, OSError):
                pass
            if self.p.poll() is None:
                try:
                    self.p.kill()
                except OSError:
                    pass
            try:
                self.p.wait()
            except OSError:
                pass
        self.p = None
        self.mode = None
        self.cam_kn = None

    def send(self, line):
        try:
            self.p.stdin.write((line + "\n").encode("ascii"))
            self.p.stdin.flush()
            return True
        except (IOError, OSError) as e:
            if getattr(e, "errno", None) not in (errno.EPIPE, errno.EINVAL, None):
                log("send: %s" % e)
            self.stop("write failed")
            return False

    def fileno(self):
        return self.p.stdout.fileno()

    def read(self, now):
        """Read what the camera printed; returns the new lines."""
        try:
            chunk = os.read(self.p.stdout.fileno(), 4096)
        except OSError:
            chunk = b""
        if not chunk:
            self.stop("camera ended it")
            return []
        self.buf += chunk
        lines = self.buf.split(b"\n")
        self.buf = lines.pop()
        out = []
        for raw in lines:
            line = raw.decode("ascii", "replace").strip()
            if not line:
                continue
            self.last_line_t = now
            w = line.split(None, 1)
            word, rest = w[0], (w[1] if len(w) > 1 else "")
            if word in ("HELLO", "OK", "SET", "BYE"):
                if word == "HELLO":
                    try:
                        self.cam_default = parse_kn(rest)
                    except ValueError:
                        self.cam_default = None
                elif word in ("OK", "SET"):
                    self.cam_kn = rest[:20]
                    if self.err.startswith("set_fec") or self.err.startswith("alink_drone is not"):
                        self.err = ""
            elif word == "ERR":
                self.err = rest[:80]
            out.append(line)
        return out


def write_status(vals):
    tmp = STATUS + ".new"
    try:
        f = open(tmp, "w")
        for k in sorted(vals):
            f.write("%s=%s\n" % (k, vals[k]))
        f.close()
        os.rename(tmp, STATUS)
    except (IOError, OSError):
        pass


def kn_text(kn):
    return "%d/%d" % kn if kn else ""


def main():
    try:
        os.nice(5)
    except OSError:
        pass
    conf_mtime = None
    cfg = None
    adapter = None
    fixed = None
    mode = "auto"           # auto, alink or a fixed k/n
    sess = CameraSession()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    alink = AlinkScore()
    wfb_ts = None
    next_poll = next_send = next_status = next_alink = 0.0
    sent = None
    log("up")
    while True:
        now = time.time()
        # Settings: re-read when openipc.conf changes.
        try:
            m = os.stat(CONF).st_mtime
        except OSError:
            m = None
        if cfg is None or m != conf_mtime:
            conf_mtime = m
            new = load_conf(CONF)
            want = new.get("VIDEO_FEC", "auto").strip().lower() or "auto"
            if cfg is None or want != mode or new["FEC_LEVELS"] != cfg["FEC_LEVELS"] \
                    or new["FEC_START"] != cfg["FEC_START"]:
                try:
                    adapter = fixed = None
                    if want == "auto":
                        adapter = FecAdapter(parse_levels(new["FEC_LEVELS"]), parse_kn(new["FEC_START"]))
                        log("adaptive FEC: levels %s, start %s" % (new["FEC_LEVELS"], new["FEC_START"]))
                    elif want == "alink":
                        log("alink: the camera's alink_drone sets bitrate, MCS and FEC")
                    else:
                        fixed = parse_kn(want)
                        log("fixed FEC %s" % kn_text(fixed))
                    mode = want
                except (ValueError, IndexError) as e:
                    log("%s; using fixed %s" % (e, new["FEC_START"]))
                    mode = "fixed"
                    try:
                        fixed = parse_kn(new["FEC_START"])
                    except ValueError:
                        fixed = (8, 12)
                next_send = now
            cfg = new
        wfb_log = os.path.join(cfg["LOG_DIR"], "wfb_rx-video.log")
        extras = ("127.0.0.1", int(cfg["OSD_EXTRAS_PORT"] or 0))
        sess_mode = "alink" if mode == "alink" else "fec"

        active = os.path.exists(CAMERA_FLAG) and not os.path.exists(SETTINGS_FLAG)
        if not active:
            if sess.alive():
                sess.stop("not in camera mode")
            write_status({"mode": mode, "active": 0})
            time.sleep(1.0)
            continue

        # One decision per wfb_rx stats block (once a second).
        if now >= next_poll:
            next_poll = now + 0.25
            b = read_wfb_block(wfb_log, wfb_ts)
            if b:
                wfb_ts = b["ts"]
                if adapter:
                    why = adapter.update(now, b["all"], b["dec_ok"], b["fec"], b["lost"])
                    if why:
                        log("video FEC -> %s (%s)" % (kn_text(adapter.kn()), why))
                        next_send = now
                if mode == "alink":
                    alink.update(now, b)
        wanted = adapter.kn() if adapter else fixed
        line = "ping" if mode == "alink" else "%d %d" % wanted

        # alink scores: UDP over the tunnel, 5 a second while video comes in.
        if mode == "alink" and now >= next_alink:
            next_alink = now + ALINK_SEND_S
            pkt = alink.packet(now)
            if pkt:
                try:
                    sock.sendto(pkt, (HOST, ALINK_PORT))
                except (IOError, OSError):
                    pass

        if sess.alive() and sess.mode != sess_mode:
            sess.stop("mode changed to %s" % mode)
            sess.next_try = now
        if not sess.alive():
            if sess.p is not None:
                sess.stop("ended")
            if now >= sess.next_try:
                sess.start(now, sess_mode)
                next_send = now
        if sess.alive():
            if now >= next_send or line != sent:
                next_send = now + SEND_S
                if sess.send(line):
                    sent = line
            if sess.alive() and now - sess.last_line_t > QUIET_KILL_S:
                sess.stop("camera quiet for %d s" % QUIET_KILL_S)

        if now >= next_status:
            next_status = now + 1.0
            st = {"mode": mode, "active": 1, "want": kn_text(wanted) if wanted else "",
                  "camera": sess.cam_kn or "", "camera_default": kn_text(sess.cam_default),
                  "connected": 1 if sess.alive() and sess.cam_default else 0,
                  "error": sess.err.replace("\n", " ")}
            if mode == "alink":
                st["score"] = alink.score if alink.video and alink.score else ""
            write_status(st)
            if extras[1] and sess.cam_kn:
                try:
                    sock.sendto(("fecr=%s" % sess.cam_kn.replace("mcs", "M")).encode("ascii"), extras)
                except (IOError, OSError):
                    pass

        timeout = 0.1 if mode == "alink" else 0.25
        if sess.alive():
            try:
                r = select.select([sess.fileno()], [], [], timeout)[0]
            except (select.error, ValueError):
                r = []
            if r:
                for ln in sess.read(time.time()):
                    if not ln.startswith("OK "):
                        log("camera: %s" % ln)
        else:
            time.sleep(timeout)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
