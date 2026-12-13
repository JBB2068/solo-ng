#!/usr/bin/env python
# /opt/solo-openipc/bin/boot_ask.py  (stock Python 2.7 only)
#
# VEHICLE=ask: at power-on, ask on the controller's own screen how to fly this time
# (docs/vehicle-choice.md). Started by boot.sh in stock mode.
#
#   A        Stock SoloLink  nothing to do: the controller already boots stock
#   B        OpenIPC 5 GHz   solo-ng-mode.sh camera --boot
#   nothing for ASK_TIMEOUT_S (30): whatever was booted last time (etc/last-boot,
#            written here and by boot.sh; Stock SoloLink if there is none) (Jon, 2026-12-13)
# (Jon, 2026-12-13: A = Solo, B = OpenIPC. Before that A = OpenIPC, Pause = stock.)
#
# The screen: with the Solo-NG STM32 firmware (screen_page.py), a full-screen page
# lists the two choices and counts down. On the stock firmware, like rc_bridge.py's
# idle screen, a fake DISARMED vehicle on the stm32 daemon's port 5015 keeps the STM32
# on its flight screen, where the top bar (shot text) and the A / B labels are ours.
# Button clicks come from TCP 5016, which mode_watch.py (A + B held) and the stock
# app server read as well.
# Nothing here pauses or changes the stock services; the chosen script does that.

import os
import select
import socket
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rc_bridge as rb      # MavV1Writer, send_link_packets, ButtonClient
import screen_page          # full-screen text page (Solo-NG STM32 firmware)

BASE = "/opt/solo-openipc"
CONF = BASE + "/etc/openipc.conf"
BTN_A, BTN_B = rb.BUTTON_IDS["a"], rb.BUTTON_IDS["b"]
CHOICES = {BTN_A: ("solo", "Stock SoloLink", None),
           BTN_B: ("camera", "OpenIPC 5 GHz", ["camera", "--boot"])}
TOP_TEXT = "A=Solo  B=OpenIPC"         # up to 20 characters: the top bar's limit
LAST_BOOT = BASE + "/etc/last-boot"     # "solo" or "camera": the mode booted last time

# The text page (screen_page.py): the question, and what happens after the answer.
ASK_TITLE = "Choose |a link"
ASK_LINES = ["A   Stock SoloLink (Solo app)",
             "B   OpenIPC camera, 5.8 GHz video",
             ""]
CHOSEN_PAGE = {
    BTN_B: ("Starting |OpenIPC", ["{OpenIPC camera, 5.8 GHz", "",
                                  "Stock Wi-Fi stops now", "Video on the HDMI screen shortly"]),
    BTN_A: ("Stock |SoloLink", ["{Staying on stock SoloLink", "",
                                    "Use the Solo app as usual"]),
    None: ("Stock |SoloLink", ["{No choice made", "",
                               "Staying on stock SoloLink"]),
}
TIMEOUT_NAMES = {"solo": "Stock SoloLink", "camera": "OpenIPC 5 GHz"}
STOCK_PAGE_S = 5.0      # how long the stock confirmation stays before the normal screen


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def last_boot():
    try:
        v = open(LAST_BOOT).read().strip()
    except IOError:
        v = ""
    return v if v in TIMEOUT_NAMES else "solo"


def save_last_boot(v):
    try:
        f = open(LAST_BOOT + ".tmp", "w")
        f.write(v + "\n")
        f.flush()
        os.fsync(f.fileno())
        f.close()
        os.rename(LAST_BOOT + ".tmp", LAST_BOOT)
    except (IOError, OSError), e:
        log("last-boot not saved: %s" % e)


def conf():
    d = {}
    try:
        for line in open(CONF):
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip('"')
    except IOError:
        pass
    return d


def mono():
    """Seconds since boot. Not time.time(): the wall clock jumps when the Solo
    connects (time sync), which once ended the 30 s countdown early."""
    try:
        return float(open("/proc/uptime").read().split()[0])
    except (IOError, ValueError, IndexError):
        return time.time()


def fake_vehicle(mav):
    """rc_bridge.py's idle-screen frames: disarmed quad, STANDBY, EKF good."""
    return [mav.frame(0, 50, struct.pack("<IBBBBB", 0, 2, 3, 1, 3, 3)),
            mav.frame(1, 124, struct.pack("<IIIHHhHHHHHHb", 0, 0, 0, 0, 0, -1, 0, 0, 0, 0, 0, 0, -1)),
            mav.frame(193, 71, struct.pack("<fffffH", 0, 0, 0, 0, 0, 0x3ff))]


def ask(timeout, screen_port, button_port, page=None, fallback="Stock SoloLink"):
    """The chosen button id, or None (timeout / no button link).
    page: a screen_page.Page on the Solo-NG firmware, else None (top bar)."""
    scr = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    screen = ("127.0.0.1", screen_port)
    mav = rb.MavV1Writer(1, 1)
    buttons = rb.ButtonClient(button_port)
    seq = 0
    t0 = mono()
    deadline = None             # the countdown starts once the buttons are connected
    next_screen = 0.0
    while True:
        now = mono()
        if deadline is None:
            buttons.connect(now)
            if buttons.sock:
                deadline = now + timeout
                if page is None:
                    buttons.set_label(BTN_A, "Stock SoloLink")
                    buttons.set_label(BTN_B, "OpenIPC 5GHz")
                log("asking: A = stock, B = OpenIPC 5 GHz, no answer = %s (%d s, %s)"
                    % (fallback, timeout, "text page" if page else "top bar"))
            elif now - t0 > 90:
                log("no button link after 90 s")
                return None
        elif now >= deadline:
            log("no answer in %d s" % timeout)
            return None
        if now >= next_screen:
            next_screen = now + 1.0
            if page is not None:
                # no fake vehicle needed: the page shows over any idle screen
                if deadline is None:
                    page.show(ASK_TITLE, ASK_LINES + ["~Starting up..."])
                else:
                    left = int(deadline - now + 0.5)
                    page.show(ASK_TITLE, ASK_LINES + ["~%s in %d s" % (fallback, left)])
            else:
                seq = rb.send_link_packets(scr, screen, fake_vehicle(mav), seq)
                if deadline is not None:
                    left = int(deadline - now + 0.5)
                    buttons.set_shot(TOP_TEXT if left % 4 < 2 else "A/B: %2d s" % left)
        if not buttons.sock:
            time.sleep(0.5)
            continue
        r = select.select([buttons.sock], [], [], 0.2)[0]
        if r:
            for bid, ev, mask in buttons.read():
                if ev == rb.EV_CLICK_RELEASE and bid in CHOICES:
                    if page is None:
                        buttons.set_shot(CHOICES[bid][1][:20])
                    buttons.close()
                    return bid


def main():
    cfg = conf()
    timeout = int(cfg.get("ASK_TIMEOUT_S", "30") or 30)
    page = screen_page.Page() if screen_page.supported() else None
    log("boot_ask up (STM32 %s)" % (screen_page.stm_version() or "?"))
    last = last_boot()
    bid = ask(timeout, int(cfg.get("SCREEN_PORT", "5015")), int(cfg.get("BUTTON_PORT", "5016")), page,
              TIMEOUT_NAMES[last])
    if bid in CHOICES:
        vehicle, name, args = CHOICES[bid]
        shown = CHOSEN_PAGE[bid]
    else:
        # no answer: boot what was booted last time
        vehicle, name, args = CHOICES[BTN_B if last == "camera" else BTN_A]
        shown = CHOSEN_PAGE[BTN_B] if last == "camera" else CHOSEN_PAGE[None]
    log("chosen: %s%s" % (name, "" if bid in CHOICES else " (no answer: last boot)"))
    save_last_boot(vehicle)
    if page is not None:
        # what happens now; the firmware drops the page by itself after 20 s
        page.show(*shown)
        if not args:
            time.sleep(STOCK_PAGE_S)
            page.clear()
    if args:
        subprocess.call(["sh", BASE + "/solo-ng-mode.sh"] + args)
        log("solo-ng-mode.sh %s done" % " ".join(args))


if __name__ == "__main__":
    main()
