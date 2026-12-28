#!/usr/bin/env python
# /opt/solo-openipc/bin/cockpit_server.py  (stock Python 2.7; also runs on Python 3 for the PC tests)
#
# The live data and the buttons of Solo Web Utility's Cockpit, on the controller instead of on the
# Solo (docs/cockpit-server.md). web_front sends the Cockpit's requests here; the page stays the
# same. lib/swu/cockpit_mgr.py is the Utility's own file, unchanged, so telemetry, flight modes,
# the cameras, precision landing, RTK and Smart Shots work as before. Here are only the web
# requests and what differs because this is not the Solo.
#
#   Telemetry    over the Wi-Fi, UDP 10.1.1.10:14560, as one more telemetry client of the Solo,
#   and buttons  only while a page is open
#   Smart Shots  over the Wi-Fi to the Solo's shot manager (TCP 5507, UDP 14558), as the 3DR app
#   Video        not here: bin/cockpit_video
#   GPS          satellites for the page's compass calibration card
#   Login        site_server.py's, asked again every half a minute while a page is open
#
# The Solo's part keeps its own telemetry link for the safety checks before updates.
# Started by mode_watch.py in stock mode once a Solo is paired (COCKPIT_SERVER=1).
import json
import os
import sys
import threading
import time

from swu_service import Server, ServiceHandler, SoloAway, load, log, login_ok, solo_busy, SOLO

env = os.environ.get            # the PC tests run it elsewhere
PORT = int(env("COCKPIT_PORT", "8093"))
COPTER = env("COCKPIT_COPTER", "10.1.1.10")
TELEM_PORT = int(env("COCKPIT_TELEM_PORT", "14560"))
SHOT_PORT = int(env("COCKPIT_SHOT_PORT", "5507"))
FOLLOW_PORT = int(env("COCKPIT_FOLLOW_PORT", "14558"))
OSD_PORT = int(env("COCKPIT_OSD_PORT", "14591"))
DATA = env("COCKPIT_DATA", "/log/solo-openipc/cockpit")
LOG_MAX = 2 * 1024 * 1024

LOGIN_CHECK_S = 30.0            # a login in use is checked again this often, in the background
LOGIN_KEEP_S = 600.0            # ... and kept this long while site_server doesn't answer
LOGIN_UNUSED_S = 60.0
FLASH_CHECK_S = 3.0
GPS_FRESH_S = 5.0


class Logins(threading.Thread):
    """Telemetry is asked for 10 times a second and a button must not wait, so a login that was
    confirmed counts until the next check in the background says otherwise."""

    def __init__(self):
        super(Logins, self).__init__()
        self.daemon = True
        self.known = {}             # token -> [last yes, last used]
        self.flash_checked = 0.0

    def ok(self, token):
        if not token:
            return False
        now = time.time()
        k = self.known.get(token)
        if k is not None and 0 <= now - k[0] < LOGIN_KEEP_S:
            k[1] = now
            return True
        if not login_ok(token):
            self.known.pop(token, None)
            return False
        if len(self.known) > 50:
            self.known.clear()
        self.known[token] = [time.time(), now]
        return True

    def tick(self):
        now = time.time()
        for token, k in list(self.known.items()):
            if not 0 <= now - k[1] < LOGIN_UNUSED_S:
                self.known.pop(token, None)
            elif now - k[0] >= LOGIN_CHECK_S:
                try:
                    if login_ok(token):
                        k[0] = time.time()
                    else:
                        self.known.pop(token, None)
                except SoloAway:
                    pass
        if self.known and abs(now - self.flash_checked) >= FLASH_CHECK_S:
            self.flash_checked = now
            watch_flash()

    def run(self):
        while True:
            try:
                self.tick()
            except Exception as e:
                log("login check: %s: %s" % (type(e).__name__, e))
            time.sleep(1.0)


class FlashState(object):
    """Stands in for the Utility's flash_mgr, which cockpit_mgr looks at: is the Solo updating the
    Cube right now? Then the telemetry link is closed, as on the Solo."""
    is_flashing = False


FlashState.flash_engine = FlashState


def watch_flash():
    try:
        running = "Firmware flashing" in (solo_busy() or "")
    except SoloAway:
        return                      # as before: a full install also restarts the Solo
    if running != FlashState.is_flashing:
        log("the Solo %s the Cube" % ("is updating" if running else "has finished updating"))
    FlashState.is_flashing = running
    if running:
        cm.mav_client.paused = True     # cockpit_mgr lifts it when is_flashing is over


def twice(send):
    """A flight mode was always sent twice; this link is over the Wi-Fi, where a packet can get lost."""
    def both(*a):
        send(*a)
        time.sleep(0.05)
        send(*a)
    return both


logins = Logins()


def compass_gps():
    """Satellites and HDOP for the compass calibration card, as the Utility's compass_gps_status()."""
    cm.note_demand()
    t = cm.telemetry
    with t.lock:
        fix, sats, hdop = int(t.gps_fix_type or 0), t.satellites, t.hdop
        label, at = t.gps_fix_label, float(getattr(t, "gps_time", 0.0) or 0.0)
    age = time.time() - at if at else None
    if age is None or age >= GPS_FRESH_S:
        return {"success": True, "fresh": False, "quality": "none", "satellites": None, "hdop": None, "fix_type": None,
                "fix_label": "No GPS data", "age": None if age is None else round(age, 1)}
    sats = None if sats is None or int(sats) >= 255 else int(sats)          # 255, 99.99: not known
    hdop = None if hdop is None or float(hdop) >= 99.0 else round(float(hdop), 2)
    quality = "poor"
    if fix >= 3 and sats is not None and hdop is not None:
        quality = "good" if sats >= 10 and hdop < 1.5 else "fair" if sats >= 6 and hdop < 2.5 else "poor"
    return {"success": True, "fresh": True, "quality": quality, "satellites": sats, "hdop": hdop, "fix_type": fix,
            "fix_label": label, "age": round(age, 1)}


class Handler(ServiceHandler):
    def logged_in(self, token, path, read):
        return logins.ok(token)

    def gimbal_updating(self):
        return "gimbal" in (solo_busy() or "")

    def get(self, path, query, body, token):
        if path == "/api/telemetry":
            since = query.get("msgs_since", [None])[0]
            if since is not None and since != "none":
                try:
                    since = int(since)
                except ValueError:
                    since = -1
            cm.note_demand()
            self.answer(cm.get_telemetry_dict(since))
        elif path == "/api/calib/gps":
            self.answer(compass_gps())
        elif path == "/api/precland/check":
            if self.gimbal_updating():
                self.answer({"ready": False, "message": "A gimbal firmware update is running."})
                return
            v = cm.precland.client.read_params(cm.PRECLAND_PARAMS, timeout=cm.PRECLAND_CHECK_TIMEOUT,
                                               max_age=cm.PRECLAND_CHECK_MAX_AGE, resend=cm.PRECLAND_CHECK_RESEND)
            cm.precland.set_cube_lag(v.get("PLND_LAG"))
            self.answer(cm.precland.check_report(v))
        elif path == "/api/camera/check":
            if self.gimbal_updating():
                self.answer({"siyi": False, "ready": False, "message": "A gimbal firmware update is running."})
                return
            self.answer(cm.gimbal_camera.check_report(cm.mav_client.read_params(
                cm.GIMBAL_PARAMS, timeout=cm.GIMBAL_CHECK_TIMEOUT, max_age=cm.GIMBAL_CHECK_MAX_AGE,
                resend=cm.GIMBAL_CHECK_RESEND)))
        else:
            self.refuse("Endpoint not found", 404)

    def post(self, path, query, body, token):
        if path == "/api/precland/note":
            ok, msg = cm.precland.note(body)
            self.answer({"ok": ok, "message": msg})
            return
        cm.note_demand()
        if path == "/api/action":
            r = cm.handle_action(body.get("action", ""), body.get("mode", body.get("custom_mode", None)))
            log("%s %s: %s" % (str(body.get("action"))[:30], json.dumps(body.get("mode"))[:80], r.get("message")))
            self.answer(r)
        elif path == "/api/precland/target":
            ok, msg = cm.precland.report_target(body)
            self.answer({"ok": ok, "message": msg})
        elif path == "/api/follow/location":
            ok, msg = cm.pilot_location.report(body)
            self.answer({"ok": ok, "message": msg})
        elif path == "/api/rtk/rtcm":
            ok, msg = cm.rtk_corrections.report(body)
            self.answer({"ok": ok, "message": msg, "rtk": cm.rtk_corrections.status()})
        else:
            self.refuse("Endpoint not found", 404)


def set_up(cm):
    """cockpit_mgr takes this controller for the Solo: give it the Solo's addresses."""
    cm.SOLO_TELEM_INJECT = (COPTER, TELEM_PORT)
    cm.mav_client.host, cm.mav_client.port = COPTER, TELEM_PORT
    cm.telemetry.copter_ip, cm.telemetry.copter_port = COPTER, TELEM_PORT
    cm.smart_shots.host, cm.smart_shots.port, cm.smart_shots.follow_port = COPTER, SHOT_PORT, FOLLOW_PORT
    cm.CUBE_VERSION_RECORD = os.path.join(DATA, "cube_version")
    cm.video_manager.start = lambda: None       # the video is cockpit_video's
    # the HDMI overlay: the camera's state from here; the CPU temperature it shows is the Solo's
    cm.OSD_FEED_ADDR = ("127.0.0.1", OSD_PORT)
    cm.osd_feed.cpu_temp_file = None
    # cockpit_mgr sends a flight mode a second time with pymavlink. Loading that takes seconds here
    sys.modules["pymavlink"] = None
    cm.mav_client.send_set_mode_command = twice(cm.mav_client.send_set_mode_command)
    arm = cm.mav_client.send_arm_command
    disarm_twice = twice(arm)
    cm.mav_client.send_arm_command = lambda on=True: arm(True) if on else disarm_twice(False)
    sys.modules["flash_mgr"] = FlashState


if __name__ == "__main__":
    os.nice(12)                 # the sticks and the video go first
    if not os.path.isdir(DATA):
        os.makedirs(DATA)
    try:
        if os.fstat(1).st_size > LOG_MAX:       # mode_watch appends to one file
            os.ftruncate(1, 0)
    except (OSError, IOError):
        pass
    sys.stdout = os.fdopen(1, "w", 1)           # cockpit_mgr's lines appear at once
    cm = load("cockpit_mgr", DATA)
    set_up(cm)
    cm.start_services()
    logins.start()
    server = Server(("127.0.0.1", PORT), Handler)
    log("cockpit_server on 127.0.0.1:%d, the Solo at %s, telemetry %s:%d" % (PORT, SOLO, COPTER, TELEM_PORT))
    server.serve_forever()