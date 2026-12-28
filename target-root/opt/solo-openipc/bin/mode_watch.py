#!/usr/bin/env python
# /opt/solo-openipc/bin/mode_watch.py  (stock Python 2.7 only)
#
# Stock-mode half of the Solo / Solo-NG switch: watches the stock stm32
# daemon's button events (TCP 5016, the same stream the stock app_server reads)
# and runs "solo-ng-mode.sh ng" (camera mode) when A and B are both held for 3 s
# with VEHICLE=camera. With solo / ask, A + B is only the stock pairing gesture.
# (WFB-NG 2.4 GHz with the Solo was removed on 2026-12-13.)
#
# It also tells the user what is going on, on the controller screen, while in stock
# mode (docs/vehicle-choice.md, "On the screen"):
#   - at power-on, which mode the controller starts in (a few seconds);
#   - why A + B didn't switch (solo-ng-mode.sh writes the reason to MSG_FILE);
#   - that the HDMI menu (Preset 1) only works in WFB-NG mode, when no Solo is paired.
# With the Solo-NG STM32 firmware each message is a full-screen page (screen_page.py).
# On the stock firmware free text only shows on the STM32's flight screens, so with no
# Solo paired the message comes with a fake disarmed vehicle on the stm32 daemon's port
# 5015 (the same trick as rc_bridge.py's idle screen) for those few seconds only.
#
# In Solo-NG mode (/var/run/solo-openipc-ng exists) it lets go of the button
# port: rc_bridge.py owns the buttons then.
# Started by boot.sh; restarted by boot.sh's loop if it exits.
# It also runs bin/stock_menu.py (HDMI OSD + settings menu in stock mode) and
# bin/sprop_fill.py (stock HDMI video start) while in stock mode, and stops them
# when Solo-NG starts.

import os
import socket
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rc_bridge as rb      # MavV1Writer, send_link_packets
import screen_page          # full-screen text page (Solo-NG STM32 firmware)

BUTTON_PORT = 5016
SCREEN_PORT = 5015
A, B = 4, 5             # button ids (rc_bridge.py BUTTON_IDS)
PRESET1 = 6
PRESET2 = 7
EV_PRESS = 0
EV_CLICK_RELEASE = 2
EV_HELD = 5             # "held ~3 s" event on Open Solo 4
EV_RELEASES = (1, 2, 7, 8)
PAIR_S = 1.5            # both held within this many seconds = the combo
MODE_FLAG = "/var/run/solo-openipc-ng"
ASKING = "/var/run/solo-openipc-asking"   # boot_ask.py is asking A / B (boot.sh)
MSG_FILE = "/var/run/solo-openipc-mode.msg"     # solo-ng-mode.sh: why it didn't switch
CONF = "/opt/solo-openipc/etc/openipc.conf"
CMD = ["sh", "/opt/solo-openipc/solo-ng-mode.sh", "ng"]
COCKPIT_VIDEO = "/opt/solo-openipc/bin/cockpit_video"
START_TEXT = {"solo": "Stock SoloLink",
              "camera": "Starting OpenIPC 5G", "ask": ""}
START_AT_UPTIME_S = 40  # show the power-on mode once the stm32 screen is past its boot picture
START_SHOW_S = 15.0

# The same messages as full-screen pages: top-bar text -> (title, body lines).
# Anything else (solo-ng-mode.sh's reasons) becomes "Can't switch" + the text.
AB_HINT = "~Camera: 10.1.1.1/controller"
PAGES = {
    "Stock SoloLink": ("Stock |SoloLink", ["{Controller is in stock mode", "",
                                           "Use the Solo app as usual"]),
    "Starting OpenIPC 5G": ("Starting |OpenIPC", ["{OpenIPC camera, 5.8 GHz", "",
                                                  "Video on the HDMI screen shortly"]),
    "Menu: WFB-NG only": ("Menu |not here", ["{The settings menu (hold Preset 1)",
                                             "{works in OpenIPC camera mode only", "", AB_HINT]),
    "Switching to WFB-NG": ("Switching to |OpenIPC", ["{OpenIPC camera, 5.8 GHz", "",
                                                     "Stock Wi-Fi stops now"]),
}
PAGE_WIDTH = 34         # characters that fit a body line, about


def wrap(text, width=PAGE_WIDTH):
    """Word-wrap free text into page lines."""
    lines, cur = [], ""
    for word in text.split():
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = (cur + " " + word) if cur else word
    if cur:
        lines.append(cur)
    return lines


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def conf_value(key, default=""):
    try:
        for line in open(CONF):
            line = line.split("#", 1)[0].strip()
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"')
    except IOError:
        pass
    return default


def solo_paired():
    try:
        ip = open("/var/run/solo.ip").read().strip()
    except IOError:
        return False
    return ip not in ("", "127.0.0.1")


def uptime():
    try:
        return float(open("/proc/uptime").read().split()[0])
    except (IOError, ValueError, IndexError):
        return 1e9


def cmdlines():
    """Command lines of the running processes (BusyBox ps truncates them)."""
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                out.append(open("/proc/%s/cmdline" % p).read().replace("\0", " "))
            except IOError:
                pass
    return out


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


class Screen(object):
    """Short messages: a full-screen page (Solo-NG firmware) or the screen's top bar."""

    def __init__(self):
        self.text = ""
        self.until = 0.0
        self.fake = False
        self.next_tx = 0.0
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.mav = rb.MavV1Writer(1, 1)
        self.seq = 0
        self.page = screen_page.Page() if screen_page.supported() else None
        self.page_body = None   # (title, lines) while a page is up
        log("screen: %s" % ("text page" if self.page else "top bar (stock STM32 firmware)"))

    def show(self, text, secs, now):
        log("screen: %s" % text)
        self.text, self.until, self.next_tx = text[:20], now + secs, 0.0
        if self.page is not None:
            self.page_body = PAGES.get(text) or ("Can't |switch", ["}" + l for l in wrap(text)])
        # a fake vehicle only while no real one is there (it would mix with real telemetry)
        self.fake = not solo_paired()

    def hide(self):
        """Drop the message now (its time is up)."""
        if self.page_body is not None:
            self.page.clear()
            self.page_body = None
        self.text = ""

    def tick(self, sock, now):
        if not self.text:
            return
        if now >= self.until:
            self.hide()
            return
        if now < self.next_tx:
            return
        if self.page is not None:
            self.next_tx = now + 1.0     # re-sent so the firmware keeps it up (20 s timeout)
            self.page.show(*self.page_body)
            return
        self.next_tx = now + 0.5     # 2 Hz, steady: what worked in Jon's screen test
        if self.fake:
            f = [self.mav.frame(0, 50, struct.pack("<IBBBBB", 0, 2, 3, 1, 3, 3)),
                 self.mav.frame(1, 124, struct.pack("<IIIHHhHHHHHHb", 0, 0, 0, 0, 0, -1, 0, 0, 0, 0, 0, 0, -1)),
                 self.mav.frame(193, 71, struct.pack("<fffffH", 0, 0, 0, 0, 0, 0x3ff))]
            self.seq = rb.send_link_packets(self.udp, ("127.0.0.1", SCREEN_PORT), f, self.seq)
        if sock is not None:
            try:   # ARTOO_MSG_SET_SHOT_STRING (2002): top bar on flight screens
                t = self.text + "\0"    # NUL included: see rc_bridge.ButtonClient.set_shot
                sock.send(struct.pack("<II%ds" % len(t), 2002, len(t), t))
            except socket.error:
                pass


class StockZoom(object):
    """The zoom wheel in stock mode, as rc_bridge.py does it in Solo-NG mode: the wheel
    between the presets (stm32 input reports, TCP 5021) is the SIYI zoom through
    ArduPilot, MAV_CMD_SET_CAMERA_ZOOM (range %). Stock SoloLink has no uplink port of its
    own for us: telem_ctrl sends everything it receives on its per-destination sockets
    (stm32, tlog, app) up to the Solo, so the command goes to one of those, found in
    /proc. Only while a Solo is paired. ZOOM_WHEEL=0 turns it off, ZOOM_REVERSE=1
    turns the wheel round (openipc.conf, as for rc_bridge.py)."""

    REFIND_S = 30.0

    def __init__(self):
        self.on = conf_value("ZOOM_WHEEL", "1") == "1"
        self.rev = conf_value("ZOOM_REVERSE", "0") == "1"
        self.inputs = rb.InputClient(int(conf_value("INPUT_PORT", "5021")))
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.mav = rb.MavV1Writer(int(conf_value("GCS_SYSID", "255")), int(conf_value("GCS_COMPID", "190")))
        self.tsys = int(conf_value("TARGET_SYSID", "1"))
        self.tcomp = int(conf_value("TARGET_COMPID", "1"))
        self.port = None
        self.next_find = 0.0
        self.sent = None
        self.next_tx = 0.0

    def find_port(self):
        """A local UDP port of telem_ctrl's other than its Solo socket (telemDestPort)."""
        pid = None
        for p in os.listdir("/proc"):
            if p.isdigit():
                try:
                    if open("/proc/%s/comm" % p).read().strip() == "telem_ctrl":
                        pid = p
                        break
                except IOError:
                    pass
        if pid is None:
            return None
        inodes = set()
        try:
            for fd in os.listdir("/proc/%s/fd" % pid):
                try:
                    l = os.readlink("/proc/%s/fd/%s" % (pid, fd))
                except OSError:
                    continue
                if l.startswith("socket:["):
                    inodes.add(l[8:-1])
        except OSError:
            return None
        solo_port = 14550
        try:
            for line in open("/etc/sololink.conf"):
                if line.strip().startswith("telemDestPort"):
                    solo_port = int(line.split("=", 1)[1].split("#")[0])
        except (IOError, ValueError):
            pass
        found = []
        for line in open("/proc/net/udp").readlines()[1:]:
            f = line.split()
            if len(f) > 9 and f[9] in inodes:
                port = int(f[1].split(":")[1], 16)
                if port != solo_port:
                    found.append((int(f[9]), port))
        # the oldest socket: the stm32 / tlog destinations, there from the start
        return min(found)[1] if found else None

    def stop(self):
        """Let go of the input reports (Solo-NG mode: rc_bridge.py reads them). Never
        stay connected without reading, or the stm32 daemon's socket fills up."""
        if self.inputs.sock is not None:
            self.inputs.sock.close()
            self.inputs.sock = None
            self.inputs.wheel = None
            log("zoom: input reports released")
        self.sent = None

    def tick(self, now):
        if not self.on:
            return
        self.inputs.connect(now)
        if self.inputs.sock is None:
            return
        import select
        while select.select([self.inputs.sock], [], [], 0)[0]:
            self.inputs.read()
            if self.inputs.sock is None:
                return
        if self.inputs.wheel is None or not solo_paired():
            self.sent = None        # send the wheel's position again once a Solo is there
            return
        if self.port is None or now >= self.next_find:
            self.next_find = now + self.REFIND_S
            port = self.find_port()
            if port != self.port:
                log("zoom: telem_ctrl uplink port %s" % port)
            self.port = port
        if self.port is None or now < self.next_tx:
            return
        pct = int(round(self.inputs.wheel / 10.0))
        if self.rev:
            pct = 100 - pct
        if self.sent is None or abs(pct - self.sent) >= rb.ZOOM_STEP_PCT or \
                (pct in (0, 100) and pct != self.sent):
            if self.sent is None:
                log("zoom wheel %d -> zoom %d%%" % (self.inputs.wheel, pct))
            self.sent = pct
            self.next_tx = now + rb.ZOOM_TX_S
            try:
                self.udp.sendto(self.mav.command_long(self.tsys, self.tcomp, rb.MAV_CMD_SET_CAMERA_ZOOM,
                                                      float(rb.ZOOM_TYPE_RANGE), float(pct)),
                                ("127.0.0.1", self.port))
            except socket.error, e:
                log("zoom: %s" % e)
                self.port = None


class StockHelper(object):
    """A bin/ script that runs while in stock mode with a Solo paired. It first starts once
    the A / B question at power-on is answered (boot.sh's ASKING file), so the question shows
    only the boot picture. Once running it stays up through short link drops.
      stock_menu.py  HDMI OSD + settings menu + camera button + last known position
      sprop_fill.py  starts the stock HDMI video when the Solo sends no sprop
      cockpit_video  the Cockpit's live video for phones and PCs (a C program)
      site_server.py  Solo Web Utility's pages and login, also without a Solo (web_front sends
                      the browsers there)
      param_server.py  its parameters, presets and calibration (the same way)
      cockpit_server.py  its Cockpit's live data and buttons (the same way)"""

    def __init__(self, name, wanted=lambda: True, argv=None, alone=False):
        self.name, self.wanted, self.alone = name, wanted, alone
        self.argv = argv or ["python", "/opt/solo-openipc/bin/%s.py" % name]
        self.p = None
        self.next = 0.0

    def tick(self, now, stock):
        if self.p is not None and self.p.poll() is not None:
            log("%s.py exited %d" % (self.name, self.p.returncode))
            self.p = None
        if not stock:
            if self.p is not None:
                self.p.terminate()
                self.p.wait()
                self.p = None
                log("%s.py stopped (Solo-NG)" % self.name)
            return
        if self.p is None and now >= self.next and (self.alone or solo_paired()) and not os.path.exists(ASKING) and \
                self.wanted():
            self.next = now + 10.0
            out = open("/log/solo-openipc/%s.log" % self.name, "a")
            self.p = subprocess.Popen(self.argv, stdout=out, stderr=out, close_fds=True)
            out.close()
            log("%s.py started" % self.name)


def main():
    sock = None
    # stock_menu always runs: it also keeps the last known GPS position (bin/last_pos.py)
    helpers = [StockHelper("stock_menu"),
               StockHelper("sprop_fill"),
               StockHelper("cockpit_video", lambda: conf_value("COCKPIT_VIDEO", "1") == "1" and
                           os.access(COCKPIT_VIDEO, os.X_OK), [COCKPIT_VIDEO, "--auth", "127.0.0.1:8094"]),
               StockHelper("site_server", lambda: conf_value("WEB_FRONT", "1") == "1", alone=True),
               StockHelper("param_server", lambda: conf_value("PARAM_SERVER", "1") == "1" and
                           conf_value("WEB_FRONT", "1") == "1"),
               StockHelper("cockpit_server", lambda: conf_value("COCKPIT_SERVER", "1") == "1" and
                           conf_value("WEB_FRONT", "1") == "1")]
    zoom = StockZoom()
    buf = ""
    held = {}
    preset2_down = False
    child = None
    screen = Screen()
    msg_seen = mtime(MSG_FILE)
    start_text = None if os.path.exists(MODE_FLAG) else START_TEXT.get(conf_value("VEHICLE", "solo"), "")
    if start_text is not None and uptime() > 180:
        start_text = "Stock SoloLink"   # restarted later on: say where it is, not the power-on plan
    log("mode_watch up")
    while True:
        now = uptime()
        if child is not None and child.poll() is not None:
            log("solo-ng-mode.sh ng exited %d" % child.returncode)
            child = None
        for h in helpers:
            h.tick(now, not os.path.exists(MODE_FLAG))
        if os.path.exists(MODE_FLAG):
            if sock:
                sock.close()
                sock = None
                log("Solo-NG mode: button port released")
            zoom.stop()
            # stop re-sending; a page up now ("Switching to WFB-NG") stays until the
            # firmware's 20 s timeout, then rc_bridge's screen shows
            screen.text = ""
            screen.page_body = None
            time.sleep(1)
            continue
        if mtime(MSG_FILE) > msg_seen:
            msg_seen = mtime(MSG_FILE)
            try:
                screen.show(open(MSG_FILE).read().strip(), 10.0, now)
            except IOError:
                pass
        screen.tick(sock, now)
        zoom.tick(now)
        if sock is None:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1.0)
            try:
                s.connect(("127.0.0.1", BUTTON_PORT))
            except socket.error, e:
                s.close()
                time.sleep(2)
                continue
            s.settimeout(0.25)
            sock, buf = s, ""
            log("connected to button events on tcp %d" % BUTTON_PORT)
        if start_text and uptime() >= START_AT_UPTIME_S:
            # not straight away: at power-on the stm32 screen is still on its boot
            # picture for a while and drops anything sent before that
            screen.show(start_text, START_SHOW_S, now)
            start_text = None
        try:
            d = sock.recv(1024)
        except socket.timeout:
            continue
        except socket.error, e:
            d = ""
        if not d:
            log("button connection closed")
            sock.close()
            sock = None
            time.sleep(1)
            continue
        buf += d
        while len(buf) >= 12:
            ts, bid, ev, mask = struct.unpack("<QBBH", buf[:12])
            buf = buf[12:]
            if bid == PRESET2:
                if ev == EV_PRESS:
                    preset2_down = True
                elif ev in EV_RELEASES:
                    preset2_down = False
            # Long hold of Preset 1 = the HDMI menu (a click is the gimbal preset);
            # with Preset 2 held too it's the settings-mode combo instead.
            if bid == PRESET1 and ev == EV_HELD and not preset2_down and not solo_paired() and \
                    conf_value("MENU", "1") != "1":
                screen.show("Menu: WFB-NG only", 8.0, uptime())
            if bid in (A, B) and ev == EV_HELD:
                now = uptime()
                held[bid] = now
                if A in held and B in held and abs(held[A] - held[B]) <= PAIR_S:
                    held.clear()
                    if conf_value("VEHICLE", "solo") != "camera" or solo_paired():
                        log("A + B held: stock pairing gesture only (VEHICLE=%s, Solo paired: %s)"
                            % (conf_value("VEHICLE", "solo"), solo_paired()))
                    elif child is None:
                        log("A + B held: switching to camera mode")
                        screen.show("Switching to WFB-NG", 15.0, now)
                        devnull = open(os.devnull, "w")
                        child = subprocess.Popen(CMD, stdout=devnull, stderr=devnull,
                                                 close_fds=True)
                        devnull.close()
                    else:
                        log("A + B held: a switch is already running")


if __name__ == "__main__":
    main()
