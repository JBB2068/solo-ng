#!/usr/bin/env python
# /opt/solo-openipc/bin/solo_holds.py  (stock Python 2.7 only)
#
# Short and long holds of A / B in stock SoloLink mode. Open Solo's shotmanager on the
# Solo already acts on them (extFunctions.py): on every hold it looks up
# "{button},{event} = {shot}, {mode}, {func}" in the [extFunctions] section of
# /usr/bin/extSettings.conf on the Solo. Button A 4, B 5; event 7 = short hold (about
# 2 s, on release), 5 = long hold (3 s). -1 = none. Here each hold gets ONE of a shot, a
# mode or a func (landing gear, servos 6-8, gripper, gimbal lock): "s<n>", "m<n>", "f<n>".
#
# Nothing is installed on the Solo (Jon, 2026-12-13): the controller logs in to it with
# the stock Solo root login (Jon chose this, 2026-12-14) through our own dbclient
# (bin/dropbearmulti) and reads / rewrites that one file, keeping
# extSettings.conf.bak-solong the first time.
#
# Values here are the menu's: "m<mode>" (ArduCopter mode, m-1 = nothing) or "s<shot>".
#   python solo_holds.py                 print the four holds
#   python solo_holds.py SOLO_A_LONG=m5  set, then print

import os
import socket
import struct
import subprocess
import sys
import threading
import time

BASE = "/opt/solo-openipc"
DBM = BASE + "/bin/dropbearmulti"
SSH_HOME = BASE + "/etc/solo-ssh"
SOLO_PW = "TjSDBkAu"             # the stock 3DR Solo root password
EXT_CONF = "/usr/bin/extSettings.conf"
HOLDS = [("SOLO_A_SHORT", "4,7"), ("SOLO_A_LONG", "4,5"),
         ("SOLO_B_SHORT", "5,7"), ("SOLO_B_LONG", "5,5")]
KEYS = dict(HOLDS)
TIMEOUT = 8.0

# Stock mode: the A / B buttons are the Solo's shotmanager settings (what the Solo app
# sets): SOLO_MESSAGE_GET/SET_BUTTON_SETTING (5 / 6) on its app port, TCP 5507,
# <II type, length> + <iiii button, event, shot, mode>. Stored in the Solo's
# /etc/shotmanager.conf. Value here: "s<shot>" or "m<ArduCopter mode>".
SHOT_PORT = 5507
SOLO_BTN = {"SOLO_BTN_A": 4, "SOLO_BTN_B": 5}
SOLO_BTN_OPTS = [("m-1", "Nothing"), ("m5", "Loiter (FLY)"), ("m2", "Alt hold (manual)"),
                 ("m16", "Position hold"), ("m0", "Stabilize"), ("m13", "Sport"), ("m11", "Drift"),
                 ("m17", "Brake"), ("m3", "Auto"), ("m6", "RTL"), ("m21", "Smart RTL"), ("m9", "Land"),
                 ("s1", "Orbit shot"), ("s2", "Cable cam shot"), ("s6", "Multipoint cable cam"),
                 ("s3", "Zip line shot"), ("s7", "Pano shot"), ("s8", "Rewind shot"),
                 ("s9", "Transect shot"), ("s10", "Return home shot")]
# Holds can also run one of Open Solo's extFunctions ("f<n>", the third number in
# extSettings.conf; shot and mode are then -1). Clicks can't (shotmanager only).
SOLO_FUNCS = [(1, "Landing gear up"), (2, "Landing gear down"), (3, "Gimbal lock (toggle)"),
              (4, "Servo 6 low"), (5, "Servo 6 mid"), (6, "Servo 6 high"),
              (7, "Servo 7 low"), (8, "Servo 7 mid"), (9, "Servo 7 high"),
              (10, "Servo 8 low"), (11, "Servo 8 mid"), (12, "Servo 8 high"),
              (13, "Gripper close"), (14, "Gripper open")]
SOLO_HOLD_OPTS = SOLO_BTN_OPTS + [("f%d" % n, name) for n, name in SOLO_FUNCS]


def solo_buttons(values=None, timeout=2.0):
    """Read (and first write, values: {key: "s1"...}) the Solo's A / B settings.
    Returns {key: value} as read back, or raises socket.error."""
    try:
        ip = open("/var/run/solo.ip").read().strip()
    except IOError:
        raise socket.error("no Solo paired")
    s = socket.create_connection((ip, SHOT_PORT), timeout)
    try:
        if values:
            for k, v in values.items():
                shot, mode = (int(v[1:]), -1) if v[0] == "s" else (-1, int(v[1:]))
                s.sendall(struct.pack("<IIiiii", 6, 16, SOLO_BTN[k], 2, shot, mode))
            time.sleep(0.3)
        out, buf = {}, b""
        for k in SOLO_BTN:
            s.sendall(struct.pack("<IIiiii", 5, 16, SOLO_BTN[k], 2, 0, 0))
        end = time.time() + timeout
        while len(out) < len(SOLO_BTN) and time.time() < end:
            s.settimeout(max(0.05, end - time.time()))
            try:
                d = s.recv(4096)
            except socket.timeout:
                break
            if not d:
                break
            buf += d
            while len(buf) >= 8:
                typ, ln = struct.unpack("<II", buf[:8])
                if len(buf) < 8 + ln:
                    break
                body, buf = buf[8:8 + ln], buf[8 + ln:]
                if typ == 5 and ln == 16:
                    b, e, shot, mode = struct.unpack("<iiii", body)
                    for k, bid in SOLO_BTN.items():
                        if bid == b:
                            out[k] = ("s%d" % shot) if shot >= 0 else ("m%d" % mode)
        return out
    finally:
        s.close()


def get_all():
    """Clicks and holds: {"SOLO_BTN_A": "m5", "SOLO_A_SHORT": "m0", ...}; what can't be read
    is left out. Second value: the errors as text, "" if none."""
    out, errs = {}, []
    try:
        out.update(solo_buttons())
    except (socket.error, struct.error) as e:
        errs.append("clicks: %s" % e)
    try:
        out.update(get())
    except SoloError as e:
        errs.append("holds: %s" % e)
    return out, "; ".join(errs)


def set_all(values):
    """Write clicks and holds; returns get_all(). Raises ValueError / SoloError / socket.error."""
    click = dict((k, v) for k, v in values.items() if k in SOLO_BTN)
    hold = dict((k, v) for k, v in values.items() if k in KEYS)
    if set(values) - set(click) - set(hold):
        raise ValueError("unknown setting")
    ok_click = [v for v, _ in SOLO_BTN_OPTS]
    ok_hold = [v for v, _ in SOLO_HOLD_OPTS]
    if [v for v in click.values() if v not in ok_click] or [v for v in hold.values() if v not in ok_hold]:
        raise ValueError("bad value")
    if click:
        solo_buttons(values=click)
    if hold:
        set_holds(hold)
    return get_all()


class SoloError(Exception):
    pass


def solo_ip():
    try:
        return open("/var/run/solo.ip").read().strip()
    except IOError:
        raise SoloError("no Solo paired")


def ssh_args(cmd):
    """(argv, env) for running cmd on the Solo; raises SoloError."""
    if not os.path.exists(DBM):
        raise SoloError("no dropbearmulti")
    try:
        os.makedirs(SSH_HOME)
    except OSError:
        pass
    env = dict(os.environ, HOME=SSH_HOME, USER="root", LOGNAME="root", DROPBEAR_PASSWORD=SOLO_PW)
    # -yy: no host key check; a Solo reflash changes its key. Only the paired Solo's
    # address on the controller's own Wi-Fi is ever used.
    return [DBM, "dbclient", "-yy", "-K", "5", "root@" + solo_ip(), cmd], env


def popen(cmd):
    """Start cmd on the Solo and return the process; read its output from p.stdout
    (for big files: nothing is held in memory). Raises SoloError."""
    args, env = ssh_args(cmd)
    devnull = open(os.devnull, "r+b")
    try:
        return subprocess.Popen(args, stdin=devnull, stdout=subprocess.PIPE, stderr=devnull,
                                env=env, close_fds=True)
    except OSError as e:
        raise SoloError(str(e))
    finally:
        devnull.close()


def run(cmd, stdin_text=""):
    """Output of cmd run on the Solo; raises SoloError."""
    args, env = ssh_args(cmd)
    try:
        p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=env, close_fds=True)
    except OSError as e:
        raise SoloError(str(e))
    killed = []

    def kill():
        killed.append(1)
        try:
            p.kill()
        except OSError:
            pass
    t = threading.Timer(TIMEOUT, kill)
    t.start()
    try:
        out, err = p.communicate(stdin_text)
    finally:
        t.cancel()
    if killed:
        raise SoloError("Solo not answering")
    if p.returncode != 0:
        why = [l for l in err.strip().splitlines() if "nknown own user" not in l]
        raise SoloError((why[-1] if why else "exit %s" % p.returncode)[:80])
    return out


def parse(text):
    """{"4,7": [shot, mode, func], ...} from the [extFunctions] section."""
    out, sect = {}, ""
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("["):
            sect = s
        elif sect == "[extFunctions]" and "=" in s:
            k, v = [x.strip() for x in s.split("=", 1)]
            try:
                nums = [int(x) for x in v.split(",")]
            except ValueError:
                continue
            out[k] = (nums + [-1, -1, -1])[:3]
    return out


def to_value(entry):
    shot, mode, func = entry
    if shot >= 0:
        return "s%d" % shot
    if mode < 0 and func >= 0:
        return "f%d" % func
    return "m%d" % mode


def from_value(v):
    """(shot, mode, func) from "s1" / "m5" / "m-1" / "f13"; func None = keep the Solo's.
    ValueError if bad."""
    n = int(v[1:])
    if v[0] == "s" and 0 <= n <= 20:
        return n, -1, None
    if v[0] == "m" and -1 <= n <= 30:
        return -1, n, None
    if v[0] == "f" and 1 <= n <= 14:
        return -1, -1, n
    raise ValueError("bad value %r" % v)


def get():
    """{"SOLO_A_SHORT": "m0", ...} as on the Solo now. Raises SoloError."""
    got = parse(run("cat " + EXT_CONF))
    return dict((k, to_value(got[ev])) for k, ev in HOLDS if ev in got)


def set_holds(values):
    """Write {"SOLO_A_LONG": "m5", ...} to the Solo, then return get()."""
    new = {}
    for k, v in values.items():
        if k not in KEYS:
            raise ValueError("unknown %s" % k)
        new[KEYS[k]] = from_value(v)
    text = run("cat " + EXT_CONF)
    cur = parse(text)
    if "[extFunctions]" not in text:
        raise SoloError("no [extFunctions] in the Solo's file")
    lines, sect, done = text.split("\n"), "", set()
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("["):
            sect = s
            continue
        if sect == "[extFunctions]" and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in new:
                # one action per hold here: a mode, shot or "nothing" clears a function
                func = new[k][2] if new[k][2] is not None else -1
                lines[i] = "%s=%d, %d, %d" % (k, new[k][0], new[k][1], func)
                done.add(k)
    missing = [k for k in sorted(new) if k not in done]
    if missing:
        i = [n for n, l in enumerate(lines) if l.strip() == "[extFunctions]"][0]
        for k in missing:
            lines.insert(i + 1, "%s=%d, %d, %d" % (k, new[k][0], new[k][1],
                                                   -1 if new[k][2] is None else new[k][2]))
    body = "\n".join(lines)
    # back up once, write a new file, then swap it in
    run("[ -e {f}.bak-solong ] || cp -p {f} {f}.bak-solong; cat > {f}.new && sync && mv {f}.new {f}"
        .format(f=EXT_CONF), body)
    return get()


if __name__ == "__main__":
    try:
        vals = dict(a.split("=", 1) for a in sys.argv[1:])
        res = set_holds(vals) if vals else get()
    except (SoloError, ValueError) as e:
        print("error: %s" % e)
        sys.exit(1)
    for k, _ in HOLDS:
        print("%s=%s" % (k, res.get(k, "?")))
