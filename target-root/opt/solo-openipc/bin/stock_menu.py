#!/usr/bin/env python
# /opt/solo-openipc/bin/stock_menu.py  (stock Python 2.7 only)
#
# The HDMI OSD and the on-screen settings menu in Solo (stock SoloLink) mode, the
# same programs as in Solo-NG mode (Jon, 2026-12-13). mode_watch.py starts this while
# the controller is in stock mode and stops it when Solo-NG starts. Nothing stock is
# changed: every input is read passively.
#
#   OSD    bin/hdmi_osd with its stock defaults: it copies the MAVLink telem_ctrl sends
#          to the tlog process (lo, UDP 14583), as in SoloWebUtility2. OSD=1 in
#          openipc.conf; OSD_* look as in Solo-NG.
#   menu   bin/menu.py --stock (only the pages that make sense in stock mode). This
#          script is its "bridge", as rc_bridge.py is in Solo-NG mode:
#            - Preset 1 long hold (MENU_BUTTON) opens / closes it, only while a Solo is
#              paired and DISARMED;
#            - right stick: copied from the stm32 daemon's RC packets to the Solo
#              (UDP 5005 on the Wi-Fi, read with a packet socket only while open);
#            - A / B / Pause go to the menu (the stock app still sees them too);
#            - downlink MAVLink: the same tlog copy -> MENU_MAV_PORT;
#            - uplink MAVLink (parameters): menu.py -> MAV_UPLINK_PORT here -> one of
#              telem_ctrl's own sockets, which it sends up to the Solo (as the zoom
#              wheel in mode_watch.py).
#          It closes on arming, left stick, Fly / Home, the Solo going away, menu.py
#          going quiet (4 s) or MENU_IDLE_S without input.
#          Solo Web Utility on the Solo has the same menu on the same button. Before it opens
#          its own it asks here (UDP OWN_PORT) and leaves the button to this one. One too old
#          to ask draws its own: this one then closes until the Solo goes away.
#          The sticks are NOT held at 1500 here (stock sends them straight to the
#          Solo): the menu is only open while disarmed, as in Solo-NG.
#   camera button  a click starts / stops recording whatever the camera (Jon, 2026-12-13).
#          A GoPro in the 3DR gimbal: the Solo's shotmanager already does it on the click;
#          here only its GOPRO_HEARTBEAT is shown on the OSD. Any other camera (SIYI A8
#          through ArduPilot, MNT1_TYPE 8 / CAM1_TYPE 4): MAV_CMD_VIDEO_START_CAPTURE /
#          STOP_CAPTURE up through telem_ctrl, state from the COMMAND_ACK, as rc_bridge.py
#          does in Solo-NG mode. The state goes to the OSD as "rec=..." on OSD_EXTRAS_PORT.
#          CAM_BUTTON=0 in openipc.conf turns it off.
#   link panel  once a second the controller's Wi-Fi link to the Solo goes to the OSD as
#          "wifi=signal,rate,retry,lost" (Jon, 2026-12-18): signal (dBm, average), the speed the
#          controller sends at (Mbit/s), the share of its packets to the Solo that needed a retry
#          and the number that never arrived, both over the last second. From
#          "iw station get" (one small process a second). OSD_LINK=0 turns it off.

import array
import os
import signal
import select
import socket
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mode_watch as mw        # conf_value, solo_paired, StockZoom.find_port

BASE = "/opt/solo-openipc"
LOG_DIR = "/log/solo-openipc"
TLOG_PORT = 14583              # telem_ctrl -> tlog on lo
RC_PORT = 5005                 # stm32 -> Solo (pixrc) RC packets
BTN_PORT = 5016
PRESET1, PRESET2, CAMERA = 6, 7, 8
FLY, HOME, PAUSE = 1, 2, 3     # rc_bridge.py BUTTON_IDS
EV_PRESS, EV_CLICK_RELEASE, EV_HELD = 0, 2, 5
EV_RELEASES = (1, 2, 7, 8)
LEFT_CLOSE = 250               # us: throttle / yaw this far off centre closes it
ALIVE_S = 4.0
OWN_PORT = 14674               # "menu?" from the Solo -> "menu own" while this menu works
STICK_HZ = 20.0
OSD_DISABLE = "/var/run/solo-openipc-osd.disable"
SPLASH_RAW = "/var/run/solo-openipc-splash.raw"
MSG_GOPRO_HEARTBEAT = 215       # status, capture_mode, flags (bit 0 = recording)
GIMBAL_COMPID = 154
GOPRO_CONNECTED = 2
GOPRO_FRESH_S = 3.0
MSG_COMMAND_ACK = 77
VIDEO_START, VIDEO_STOP = 2500, 2501
CAM_WAIT_S = 2.5               # resend the video command until its COMMAND_ACK, this long
ETH_P_IP = 0x0800
ETH_P_ALL = 0x0003
PACKET_OUTGOING = 4
SO_ATTACH_FILTER = 26
SOLO_IP = "10.1.1.10"


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


USED = {0: 50, 24: 24, 33: 104, MSG_COMMAND_ACK: 143, MSG_GOPRO_HEARTBEAT: 101}    # CRC_EXTRA


def mav_frames(d):
    """(sysid, compid, msgid, payload) of the messages used here, v1 / v2, in a datagram. Only with a
    good checksum: an unchecked one read as "ARMED" for a moment on 2026-12-16 (the Cube never was)."""
    i, n = 0, len(d)
    while i < n:
        c = d[i]
        if c == "\xfe" and i + 8 <= n:
            ln = ord(d[i + 1])
            mid, end = ord(d[i + 5]), i + 6 + ln
            if end + 2 > n or mid in USED and not good(d[i + 1:end], mid, d[end:end + 2]):
                i += 1
                continue
            if mid in USED:
                yield ord(d[i + 3]), ord(d[i + 4]), mid, d[i + 6:end]
            i = end + 2
        elif c == "\xfd" and i + 12 <= n:
            ln = ord(d[i + 1])
            sig = 13 if ord(d[i + 2]) & 1 else 0
            mid = ord(d[i + 7]) | ord(d[i + 8]) << 8 | ord(d[i + 9]) << 16
            end = i + 10 + ln
            if end + 2 + sig > n or mid in USED and not good(d[i + 1:end], mid, d[end:end + 2]):
                i += 1
                continue
            if mid in USED:
                yield ord(d[i + 5]), ord(d[i + 6]), mid, d[i + 10:end]
            i = end + 2 + sig
        else:
            i += 1


def good(body, mid, crc):
    return mw.rb.x25crc(body + chr(USED[mid])) == struct.unpack("<H", crc)[0]


def udp_payload(pkt, want_dport):
    """UDP payload of an IPv4 packet to want_dport, else None."""
    if len(pkt) < 28 or ord(pkt[0]) >> 4 != 4 or ord(pkt[9]) != 17:
        return None
    ihl = (ord(pkt[0]) & 15) * 4
    if struct.unpack(">H", pkt[ihl + 2:ihl + 4])[0] != want_dport:
        return None
    return pkt[ihl + 8:]


def only_udp(sock, *ports):
    """Have the kernel pass this packet socket only UDP to these ports. Without it the stick copy also
    got the video, about 540 packets a second, each one a pass through the main loop."""
    n = len(ports)
    prog = [(0x30, 0, 0, 9), (0x15, 0, 5 + n, 17),          # protocol UDP, else drop
            (0x28, 0, 0, 6), (0x45, 3 + n, 0, 0x1fff),      # not a later fragment
            (0xb1, 0, 0, 0), (0x48, 0, 0, 2)]               # destination port
    prog += [(0x15, n - k, 0, port) for k, port in enumerate(ports)]
    prog += [(0x06, 0, 0, 0), (0x06, 0, 0, 65535)]          # drop, pass
    code = array.array("c", "".join(struct.pack("HBBI", *i) for i in prog))
    sock.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, struct.pack("HP", len(prog), code.buffer_info()[0]))


def stick_socket(osd_port):
    """Copies of the stick packets to the Solo (and of its own menu pages coming in)."""
    s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, 0)    # 0: nothing arrives before bind
    try:
        only_udp(s, RC_PORT, osd_port)
    except socket.error, e:
        log("stick copy without a filter: %s" % e)
    # ETH_P_ALL: outgoing packets only reach "all protocols" packet sockets
    s.bind(("wlan0-ap", ETH_P_ALL))
    s.setblocking(0)
    return s


def read_sticks(s, osd_port):
    """Everything waiting: (newest stick payload or None, True if the Solo drew its own menu)."""
    d, theirs = None, False
    for _ in range(200):
        try:
            pkt, addr = s.recvfrom(2048)
        except socket.error:
            break
        if addr[1] != ETH_P_IP:
            continue
        if addr[2] == PACKET_OUTGOING:
            p = udp_payload(pkt, RC_PORT)
            if p and len(p) == 26:
                d = p
        elif is_solo_menu(udp_payload(pkt, osd_port)):
            theirs = True
    return d, theirs


def is_solo_menu(d):
    """A menu page drawn by Solo Web Utility on the Solo (osd_menu.py), not its "MENU\nOFF"."""
    return bool(d) and d.startswith("MENU\n") and not d.startswith("MENU\nOFF")


class Proc(object):
    def __init__(self, name, argv):
        self.name, self.argv, self.p, self.next = name, argv, None, 0.0

    def keep(self, now):
        if self.p is not None and self.p.poll() is not None:
            log("%s exited %d" % (self.name, self.p.returncode))
            self.p = None
        if self.p is None and now >= self.next:
            self.next = now + 5.0
            out = open("%s/%s.log" % (LOG_DIR, self.name), "a")
            self.p = subprocess.Popen(self.argv, stdout=out, stderr=out, close_fds=True)
            out.close()
            log("%s started (pid %d)" % (self.name, self.p.pid))

    def stop(self):
        if self.p is not None and self.p.poll() is None:
            self.p.terminate()
            for _ in range(20):
                if self.p.poll() is not None:
                    break
                time.sleep(0.1)
            else:
                self.p.kill()
        self.p = None


class WifiLink(object):
    """The controller's Wi-Fi link to the Solo, for the OSD's link panel."""

    def __init__(self):
        self.sta, self.next_find, self.prev = None, 0.0, None

    def find(self):
        try:
            for line in open("/proc/net/arp"):
                f = line.split()
                if len(f) >= 6 and f[0] == SOLO_IP and f[2] != "0x0" and f[3] != "00:00:00:00:00:00":
                    return f[3], f[5]
        except IOError:
            pass
        return None

    def sample(self, now):
        """-> the OSD's "wifi=..." value, "none" when the Solo isn't connected."""
        if self.sta is None or now >= self.next_find:
            self.sta, self.next_find = self.find(), now + 30.0
        if self.sta is None:
            self.prev = None
            return "none"
        try:
            out = subprocess.Popen(["iw", "dev", self.sta[1], "station", "get", self.sta[0]],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   close_fds=True).communicate()[0]
        except OSError:
            out = ""
        v = {}
        for line in out.splitlines():
            if ":" in line:
                k, rest = line.split(":", 1)
                w = rest.split()
                if w:
                    v[k.strip()] = w[0]
        try:
            sig = int(v.get("signal avg", v["signal"]))
            rate = int(float(v.get("tx bitrate", "0")))
            cnt = (int(v["tx packets"]), int(v["tx retries"]), int(v["tx failed"]))
        except (KeyError, ValueError):
            self.sta, self.prev = None, None      # gone: look it up again next time
            return "none"
        retry, lost = 0, 0
        if self.prev is not None and all(a >= b for a, b in zip(cnt, self.prev)):
            sent = cnt[0] - self.prev[0]
            retry = min(99, (cnt[1] - self.prev[1]) * 100 // max(sent, 1))
            lost = cnt[2] - self.prev[2]
        self.prev = cnt
        return "%d,%d,%d,%d" % (sig, rate, retry, lost)


PROCS = []    # stopped on exit (SIGTERM from mode_watch.py)


def main():
    c = mw.conf_value
    menu_on = c("MENU", "1") == "1"
    osd_on = c("OSD", "1") == "1"

    def menu_button():
        return {"preset1": PRESET1, "preset2": PRESET2, "camera": CAMERA}.get(c("MENU_BUTTON", "preset1"), PRESET1)
    menu_btn = menu_button()
    idle_s = float(c("MENU_IDLE_S", "120") or 120)
    tsys = int(c("TARGET_SYSID", "1") or 1)
    menu_port = ("127.0.0.1", int(c("MENU_PORT", "14670")))
    mav_port = ("127.0.0.1", int(c("MENU_MAV_PORT", "14672")))
    cam_on = c("CAM_BUTTON", "1") == "1"
    extras = ("127.0.0.1", int(c("OSD_EXTRAS_PORT", "14591") or 14591))
    writer = mw.rb.MavV1Writer(int(c("GCS_SYSID", "255") or 255), int(c("GCS_COMPID", "190") or 190))
    tcomp = int(c("TARGET_COMPID", "1") or 1)
    try:
        os.makedirs(LOG_DIR)
    except OSError:
        pass

    procs = PROCS
    if osd_on and os.access(BASE + "/bin/hdmi_osd", os.X_OK):
        cmd = [BASE + "/bin/hdmi_osd", "--fb", "/dev/fb0", "--alpha", "key",
               "--extras-port", c("OSD_EXTRAS_PORT", "14591") or "14591",
               "--settings", BASE + "/etc/openipc.conf",
               "--disable-file", OSD_DISABLE]
        # Solo-NG picture under the panels while nothing decodes, not the purple colour key
        # (the same raw file start-video.sh makes).
        if not (os.path.exists(SPLASH_RAW) and os.path.getsize(SPLASH_RAW) > 0):
            os.system("zcat %s/share/solo-ng.fb.gz > %s 2>/dev/null || rm -f %s" % (BASE, SPLASH_RAW, SPLASH_RAW))
        if os.path.exists(SPLASH_RAW) and os.path.getsize(SPLASH_RAW) > 0:
            cmd += ["--splash", SPLASH_RAW]
        # Solo lost: the last picture and values stay, with a SIGNAL LOST label (Jon, 2026-12-17).
        # The Solo-NG picture then only shows before the first video.
        cmd.append("--hold")
        procs.append(Proc("osd-stock", cmd))
    if menu_on:
        procs.append(Proc("menu-stock", ["python", BASE + "/bin/menu.py", "--stock"]))

    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ctl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ctl.bind(("127.0.0.1", int(c("MENU_CTL_PORT", "14671"))))
    up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    up.bind(("127.0.0.1", int(c("MAV_UPLINK_PORT", "14560"))))
    own = None
    if menu_on:
        own = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            own.bind(("", OWN_PORT))
        except socket.error, e:
            log("udp %d: %s" % (OWN_PORT, e))
            own = None
    tlog = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(ETH_P_IP))
    tlog.bind(("lo", 0))
    rc = None                  # packet socket on the Wi-Fi, only while the menu is open
    btn, buf = None, ""
    zoomfind = mw.StockZoom.__new__(mw.StockZoom)    # just for find_port()
    uplink, next_find = None, [0.0]
    # Open Solo 4.1.0+: v2 goes up as it is, so no table (4 MB of pymavlink) is needed
    v2_up = mw.rb.stm_mavlink2()
    conv = mw.rb.MavStream({} if v2_up else mw.rb.build_v1_table(), v2_up)
    try:
        import last_pos        # last known GPS position for finding a lost drone
        poslog = last_pos.PositionLog(tsys, log=log)
    except Exception, e:
        log("last position off: %s" % e)
        poslog = None

    armed, heard_t = None, 0.0
    is_open, opened_t, input_t, alive_t = False, 0.0, 0.0, time.time()
    quiet_s = 5.0           # no telemetry this long closes the menu; longer while the autopilot restarts
    mid, next_stick = None, 0.0
    presets_down = set()
    solo_menu = False          # Solo Web Utility on the Solo shows its own menu
    gopro = None               # (status, capture_mode, flags, time) from GOPRO_HEARTBEAT
    cam_known, cam_rec = False, False   # ArduPilot camera: accepted a command once; recording
    cam_req, next_cam_tx = None, 0.0    # (command, until) while waiting for its COMMAND_ACK
    cam_msg, next_extras = None, 0.0
    wifi, next_link, link_on, next_link_conf = WifiLink(), 0.0, True, 0.0
    log("stock_menu up: osd %s, menu %s, camera button %s" % (osd_on, menu_on, cam_on))
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))

    def send_menu(s):
        try:
            out.sendto(s, menu_port)
        except socket.error:
            pass

    def find_uplink(now):
        """One of telem_ctrl's sockets that it sends up to the Solo (see mode_watch.StockZoom)."""
        if uplink is None or now >= next_find[0]:
            next_find[0] = now + 30.0
            port = zoomfind.find_port()
            return ("127.0.0.1", port) if port is not None else None
        return uplink

    def close(why):
        send_menu("close %s" % why)
        log("menu closed: %s" % why)
        return False

    while True:
        now = time.time()
        for p in procs:
            p.keep(now)
        if btn is None and (menu_on or cam_on):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1.0)
            try:
                s.connect(("127.0.0.1", BTN_PORT))
                s.setblocking(0)
                btn, buf = s, ""
                log("connected to button events")
            except socket.error:
                s.close()
        if is_open and rc is None:
            try:
                rc = stick_socket(extras[1])
            except socket.error, e:
                log("no stick copy: %s" % e)
                rc = None
        if not is_open and rc is not None:
            rc.close()
            rc = None
        rl = [ctl, up, tlog] + [x for x in (btn, rc, own) if x is not None]
        try:
            r = select.select(rl, [], [], 0.25)[0]
        except select.error:
            continue
        now = time.time()
        close_why = None
        if solo_menu and not mw.solo_paired():
            solo_menu = False
        if tlog in r:
            pkt = tlog.recv(65535)
            d = udp_payload(pkt, TLOG_PORT)
            if d:
                if menu_on:
                    try:
                        out.sendto(d, mav_port)
                    except socket.error:
                        pass
                for sysid, compid, msgid, pl in mav_frames(d):
                    if poslog is not None and msgid in (0, 24, 33) and compid == 1:
                        try:
                            poslog.feed(sysid, msgid, pl, now)
                        except Exception, e:
                            log("last position off: %s" % e)
                            poslog = None
                    if msgid == 0 and sysid == tsys and compid == 1 and len(pl) >= 7:
                        a = bool(ord(pl[6]) & 128)
                        if a != armed:
                            log("vehicle %s" % ("ARMED" if a else "disarmed"))
                        armed, heard_t = a, now
                    elif msgid == MSG_GOPRO_HEARTBEAT and compid == GIMBAL_COMPID and len(pl) >= 3:
                        gopro = (ord(pl[0]), ord(pl[1]), ord(pl[2]), now)
                    elif msgid == MSG_COMMAND_ACK and cam_req and len(pl) >= 3 and \
                            struct.unpack("<H", pl[0:2])[0] == cam_req[0]:
                        start = cam_req[0] == VIDEO_START
                        if ord(pl[2]) == 0:
                            cam_known, cam_rec = True, start
                            log("camera: recording %s" % ("started" if start else "stopped"))
                        else:
                            log("camera: video %s refused (COMMAND_ACK %d)"
                                % ("start" if start else "stop", ord(pl[2])))
                            cam_msg = ("No camera" if ord(pl[2]) == 3 else "Camera refused", now + 4.0)
                        cam_req = None
                        next_extras = 0.0
        if up in r:
            d = up.recv(4096)
            uplink = find_uplink(now)
            # menu.py writes MAVLink v2; the stock SoloLink path only passes v1 (2026-12-13:
            # v2 PARAM_REQUEST_READ never answered), so convert as rc_bridge.py does for the screen.
            # Open Solo 4.1.0+ passes v2 end to end: MavStream then leaves it unchanged.
            d = "".join(conv.feed(d))
            if d and uplink is not None and mw.solo_paired():
                try:
                    out.sendto(d, uplink)
                except socket.error, e:
                    log("uplink: %s" % e)
                    uplink = None
        if own is not None and own in r:
            try:
                d, addr = own.recvfrom(64)
                if d == "menu?" and now - alive_t < ALIVE_S:
                    own.sendto("menu own", addr)
                    solo_menu = False      # it asks, so it won't draw its own
            except socket.error:
                pass
        if ctl in r:
            d = ctl.recv(256)
            if d.startswith("alive"):
                alive_t = now
                if d != "alive":
                    input_t = now              # a calibration runs: not idle
                quiet_s = 45.0 if d == "alive restart" else 5.0
            elif d.startswith("close") and is_open:
                is_open = close("by itself")      # menu.py takes it off the screen on this answer
        if rc is not None and rc in r:
            d, theirs = read_sticks(rc, extras[1])
            if theirs:
                solo_menu, close_why = True, "Solo Web Utility shows its own"
            if d:
                ch = struct.unpack("<8H", d[10:26])     # throttle, roll, pitch, yaw, ...
                if mid is None:
                    mid = (ch[0], ch[3])
                if abs(ch[0] - 1500) > LEFT_CLOSE and abs(ch[0] - mid[0]) > 50 or \
                        abs(ch[3] - 1500) > LEFT_CLOSE and abs(ch[3] - mid[1]) > 50:
                    close_why = "left stick"
                elif now >= next_stick:
                    next_stick = now + 1.0 / STICK_HZ
                    send_menu("stick %d %d %d %d" % (ch[1], ch[2], ch[0], ch[3]))
                    if abs(ch[1] - 1500) > 150 or abs(ch[2] - 1500) > 150:
                        input_t = now
        if btn is not None and btn in r:
            try:
                d = btn.recv(1024)
            except socket.error:
                d = ""
            if not d:
                log("button connection closed")
                btn.close()
                btn = None
            buf += d
            while len(buf) >= 12:
                ts, bid, ev, mask = struct.unpack("<QBBH", buf[:12])
                buf = buf[12:]
                if not is_open and ev == EV_HELD:
                    menu_btn = menu_button()     # changed in the menu or on the phone page
                if bid in (PRESET1, PRESET2):
                    if ev == EV_PRESS:
                        presets_down.add(bid)
                    elif ev in EV_RELEASES:
                        presets_down.discard(bid)
                toggle = bid == menu_btn and (
                    (ev == EV_HELD and not (presets_down - set([menu_btn]))) or
                    (ev == EV_CLICK_RELEASE and is_open))
                if toggle and solo_menu and not is_open:
                    toggle = False
                if toggle and is_open:
                    close_why = "button"
                elif toggle:
                    if not mw.solo_paired() or armed is None or now - heard_t > 3.0:
                        log("menu: no Solo telemetry")
                    elif armed:
                        log("menu: vehicle armed, not opening")
                    else:
                        try:
                            os.remove(OSD_DISABLE)    # the menu draws through the OSD
                        except OSError:
                            pass
                        send_menu("open")
                        is_open, opened_t, input_t, mid = True, now, now, None
                        log("menu opened")
                elif is_open and bid in (FLY, HOME) and ev == EV_PRESS:
                    close_why = "flight button"
                elif is_open and bid != menu_btn:
                    send_menu("btn %d %d" % (bid, ev))
                    input_t = now
                elif cam_on and bid == CAMERA and ev == EV_CLICK_RELEASE:
                    gp_on = gopro is not None and now - gopro[3] < GOPRO_FRESH_S and gopro[0] == GOPRO_CONNECTED
                    if gp_on:
                        log("camera button: GoPro (the Solo's shotmanager records)")
                    elif not mw.solo_paired() or now - heard_t > 3.0:
                        log("camera button: no Solo telemetry")
                        cam_msg = ("No vehicle", now + 4.0)
                    else:
                        cmd = VIDEO_STOP if cam_rec else VIDEO_START
                        log("camera button: video %s" % ("stop" if cam_rec else "start"))
                        cam_req, next_cam_tx = (cmd, now + CAM_WAIT_S), now
                    next_extras = 0.0
        if cam_req:
            if now >= cam_req[1]:
                log("camera: no answer to the video command")
                cam_msg = ("Camera not answering", now + 4.0)
                cam_req, next_extras = None, 0.0
            elif now >= next_cam_tx:
                next_cam_tx = now + 0.5
                uplink = find_uplink(now)
                if uplink is not None and mw.solo_paired():
                    try:
                        out.sendto(writer.command_long(tsys, tcomp, cam_req[0], 0.0, 0.0), uplink)
                    except socket.error, e:
                        log("uplink: %s" % e)
                        uplink = None
        if cam_on and now >= next_extras:
            next_extras = now + 1.0
            gp_on = gopro is not None and now - gopro[3] < GOPRO_FRESH_S and gopro[0] == GOPRO_CONNECTED
            parts = []
            if gp_on:
                parts.append("rec=%d;res=%s" % (gopro[2] & 1, "PHOTO" if gopro[1] == 1 else "GoPro"))
            elif cam_known:
                parts.append("rec=%d;res=" % cam_rec)
            if cam_msg and now < cam_msg[1]:
                parts.append("msg=%s" % cam_msg[0])
            if parts:
                try:
                    out.sendto(";".join(parts), extras)
                except socket.error:
                    pass
        if osd_on and now >= next_link:
            next_link = now + 1.0
            if now >= next_link_conf:
                next_link_conf = now + 5.0
                link_on = c("OSD_LINK", "1") != "0"
            if link_on:
                try:
                    out.sendto("wifi=" + wifi.sample(now), extras)
                except socket.error:
                    pass
        if is_open:
            if armed:
                close_why = close_why or "armed"
            elif not mw.solo_paired() or now - heard_t > quiet_s:
                close_why = close_why or "no telemetry"
            elif now - alive_t > ALIVE_S:
                close_why = close_why or "menu.py not answering"
            elif now - input_t > idle_s:
                close_why = close_why or "idle"
            if close_why:
                is_open = close(close_why)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    finally:
        for p in PROCS:
            p.stop()
        log("stock_menu stopped")
