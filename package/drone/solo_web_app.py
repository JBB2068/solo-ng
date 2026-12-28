#!/usr/bin/env python
# -*- coding: utf-8 -*-
# The Solo's part of Solo Web Utility (Python 2.7; also runs on 3 for the PC tests).
#
# The website lives on the controller, http://10.1.1.1/ (docs/site-server.md). Here is only what has to
# run on the Solo, and web_front on the controller passes those requests on:
#
#   /api/flash/ /api/firmware/   Open Solo and the Cube's firmware (its USB cable is on the Solo)
#   /api/gimbal/ /api/golden/    the gimbal's firmware, the factory reset partitions
#   /api/logviewer/ /api/logs/   the logs on the Solo and on the Cube's SD card
#   /api/wifi/ /api/pair/        the Solo's way to the internet, pairing
#   /api/status /api/busy /api/version
#
# The work is done by the Utility's own files next to this one, unchanged. The file has the Utility's old
# name because the start line in /etc/inittab and Open Solo's images have it.
# Login: auth.py asks the controller. An update doesn't start while the controller works on the Cube.
# A Full Install erases the controller: controller_keep.py saves its programs first and puts them back.
import json
import os
import signal
import socket
import sys
import threading
import time

if sys.version_info[0] < 3:         # the log file gets each line at once
    sys.stdout = os.fdopen(sys.stdout.fileno(), "w", 0)
    sys.stderr = os.fdopen(sys.stderr.fileno(), "w", 0)

try:
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn
    from urllib.parse import parse_qs, urlparse
except ImportError:
    from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer
    from SocketServer import ThreadingMixIn
    from urlparse import parse_qs, urlparse

for _s in (signal.SIGHUP, signal.SIGPIPE):
    signal.signal(_s, signal.SIG_IGN)

HERE = os.path.dirname(os.path.abspath(__file__))
for _d in ("bin/gimbal_update", "bin/golden_update", "modules/log_viewer"):
    sys.path.insert(0, os.path.join(HERE, *_d.split("/")))

import arducopter_builder           # noqa: E402
import auth                         # noqa: E402
import cockpit_mgr                  # noqa: E402
import controller_keep              # noqa: E402
import flash_mgr                    # noqa: E402
import pair_mgr                     # noqa: E402
import version_mgr                  # noqa: E402
import wifi_mgr                     # noqa: E402


def optional(name):
    """A tool that is broken only takes its own buttons away."""
    try:
        return __import__(name)
    except Exception as e:
        print("[!] %s unavailable: %s" % (name, e))
        return None


gimbal_update, golden_update = optional("gimbal_update"), optional("golden_update")
log_viewer_api = optional("log_viewer_api")

PORT = 80
SITE = "http://10.1.1.1/"
MAX_BODY = 64 * 1024 * 1024
NOT_BUSY_FIRST = ("/api/flash/start", "/api/firmware/update", "/api/gimbal/start", "/api/golden/start")


def running(tool):
    try:
        return tool is not None and tool.running_pid() is not None
    except Exception:
        return False


def busy_now():
    """What must not be interrupted by replacing, removing or restarting this program, or None.
    The controller asks (GET /api/busy) before it installs this package or works on the Cube."""
    if flash_mgr.flash_engine.is_flashing:
        return "Firmware flashing is in progress"
    if running(gimbal_update):
        return "A gimbal firmware update is running"
    if running(golden_update):
        return "A factory reset partition is being updated"
    return None


def is_armed(wait=2.5):
    try:
        return bool(cockpit_mgr.is_vehicle_armed(wait=wait))
    except Exception:
        return False


def system_status():
    linked = pair_mgr.is_controller_linked(timeout=0.6)
    st = os.statvfs("/")
    v = version_mgr.get_version_info()
    return {"part": "solo", "copter_online": True, "controller_online": linked, "paired": linked,
            "status_text": "Paired & Connected" if linked else "Not Connected",
            "pixhawk_version": cockpit_mgr.get_cube_version(), "utility_version": v.get("version"),
            "iteration": v.get("iteration", 1), "disk_free_mb": int(st.f_bavail * st.f_frsize >> 20),
            "server_time": time.strftime("%Y-%m-%d %H:%M:%S"), "armed": is_armed(0.8)}


class Refused(Exception):
    def __init__(self, message, status=400):
        Exception.__init__(self, message)
        self.status = status


def need(tool, what):
    if tool is None:
        raise Refused("%s is not installed." % what, 404)
    return tool


def online():
    try:
        wifi_mgr.ensure_copter_internet_route()
    except Exception:
        pass


# ------------------------------------------------------------------------------ reading
def get_firmware_check(q):
    online()
    return arducopter_builder.update_engine.check_version_quick()


def get_firmware_list(q):
    d = flash_mgr.list_firmware_choices((q.get("cube_type") or ["solo"])[0])
    d["success"] = True
    return d


PUBLIC = {
    "/api/status": lambda q: system_status(),
    "/api/busy": lambda q: {"busy": busy_now()},
    "/api/version": lambda q: version_mgr.get_version_info(),
    "/api/pair/status": lambda q: pair_mgr.pair_engine.get_state(),
    "/api/pair/check": lambda q: pair_mgr.pair_engine.check_paired_status(),
    "/api/firmware/check": get_firmware_check,
    "/api/firmware/status": lambda q: arducopter_builder.update_engine.get_state(),
}
GET = {
    "/api/flash/status": lambda q: flash_mgr.flash_engine.get_state(),
    "/api/flash/firmware": get_firmware_list,
    "/api/golden/status": lambda q: need(golden_update, "The factory reset partition tool").get_status(),
    "/api/gimbal/status": lambda q: need(gimbal_update, "The gimbal update tool").get_status(),
    "/api/wifi/status": lambda q: wifi_mgr.get_wifi_status(),
    "/api/wifi/scan": lambda q: wifi_mgr.scan_wifi_networks(),
}


# ----------------------------------------------------------------------------- changing
def said(result, status=400):
    """(ok, message) of the Utility's files -> the answer."""
    ok, msg = result
    if not ok:
        raise Refused(msg, status)
    return {"success": True, "message": msg}


def flash_start(b):
    mode = b.get("install_mode", "full")
    note = ""
    if mode == "full":          # it erases the controller, and the website with it
        ok, msg = controller_keep.save()
        if not ok:
            raise Refused("Nothing was changed: the controller's programs could not be saved first (%s)." % msg, 409)
        note = " " + msg
    r = said(flash_mgr.flash_engine.start_flash(b.get("cube_type", "solo"), mode, b.get("firmware") or None))
    if note:
        flash_mgr.flash_engine.log("[*]" + note, "INFO")
    r["message"] += note
    return r


def flash_upload(b):
    if flash_mgr.flash_engine.is_flashing:
        raise Refused("Flashing in progress; upload the file after it finishes.", 409)
    try:
        c = flash_mgr.save_custom_apj(b.get("filename", ""), b.get("content") or "")
    except ValueError as e:
        raise Refused("Not a usable firmware file: %s" % e)
    print("[flash] custom firmware uploaded: %s (board_id %s)" % (c.get("file"), c.get("board_id")))
    return {"success": True, "firmware": c, "message": "Uploaded %s" % c.get("file")}


def flash_reset(b):
    flash_mgr.flash_engine.reset_state()
    return {"success": True, "message": "Flashing state reset."}


def firmware_update(b):
    online()
    return said(arducopter_builder.update_engine.start_update_routine(force=bool(b.get("force", False))))


def golden_start(b):
    g, target, action = need(golden_update, "The factory reset partition tool"), b.get("target", ""), b.get("action", "")
    r = g.start(target, action)
    print("[golden] %s %s requested: %s" % (target, action, r[1]))
    return said(r, 409)


def golden_reset(b):
    if not need(golden_update, "The factory reset partition tool").reset_status():
        raise Refused("A factory reset partition job is still running.", 409)
    return {"success": True, "message": "Status cleared."}


def gimbal_start(b):
    r = need(gimbal_update, "The gimbal update tool").start()
    print("[gimbal] start requested: %s" % r[1])
    return said(r, 409)


def gimbal_reset(b):
    if not need(gimbal_update, "The gimbal update tool").reset_status():
        raise Refused("The gimbal update is still running.", 409)
    return {"success": True, "message": "Gimbal update status cleared."}


def gimbal_boot_updater(b):
    g, action = need(gimbal_update, "The gimbal update tool"), b.get("action", "")
    if running(g):
        raise Refused("A gimbal firmware update is running. Wait until it has finished.", 409)
    do = {"install": g.install_boot_updater, "restore": g.restore_boot_updater,
          "enable_install": lambda: "install button " + g.set_boot_updater_install_enabled(True),
          "disable_install": lambda: "install button " + g.set_boot_updater_install_enabled(False)}.get(action)
    if do is None:
        raise Refused("Unknown action.")
    try:
        res = do()
    except g.GimbalUpdateError as e:
        raise Refused(str(e)[:1].upper() + str(e)[1:] + ".", 409)
    print("[gimbal] boot updater %s: %s" % (action, res))
    return {"success": True, "message": "Boot updater: %s" % res, "boot_updater": g.boot_updater_state()}


def wifi_connect(b):
    return said(wifi_mgr.connect_home_wifi(b.get("ssid", "").strip(), b.get("password", "").strip(), b.get("security")))


POST = {
    "/api/flash/start": flash_start, "/api/flash/upload-apj": flash_upload, "/api/flash/reset": flash_reset,
    "/api/firmware/update": firmware_update, "/api/golden/start": golden_start, "/api/golden/reset": golden_reset,
    "/api/gimbal/start": gimbal_start, "/api/gimbal/reset": gimbal_reset, "/api/gimbal/boot-updater": gimbal_boot_updater,
    "/api/wifi/connect": wifi_connect,
    "/api/wifi/bidirectional": lambda b: said(wifi_mgr.set_bidirectional(b.get("enable", True))),
    "/api/wifi/reset-default": lambda b: {"success": True, "message": wifi_mgr.reset_to_default_ap()[1]},
}
WHILE_ARMED = {                     # never
    "/api/flash/start": "Firmware flashing is strictly prohibited while vehicle is ARMED!",
    "/api/firmware/update": "Firmware update routine prohibited while vehicle is ARMED!",
    "/api/golden/start": "the factory reset partition cannot be changed while the vehicle is ARMED!",
    "/api/gimbal/start": "the gimbal cannot be updated while the vehicle is ARMED!",
    "/api/wifi/connect": "Connecting to home Wi-Fi is prohibited while vehicle is ARMED!",
}

ELSEWHERE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Solo Web Utility</title><style>body{font:18px/1.5 sans-serif;max-width:32em;margin:3em auto;padding:0 1em;
background:#14181f;color:#e8ecf2}a{color:#6db3ff}</style></head><body><h1>Solo Web Utility</h1>
<p>It is on the controller now: <a href="http://10.1.1.1/">http://10.1.1.1/</a></p>
<p>If nothing opens there, run the setup program again.</p></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def token(self, cookie):
        """?token=, the headers, and for reading only the cookie."""
        t = parse_qs(urlparse(self.path).query).get("token", [""])[0] or self.headers.get("X-Auth-Token") or \
            self.headers.get("Authorization") or ""
        if t.lower().startswith("bearer "):
            t = t[7:]
        for c in (self.headers.get("Cookie") or "").split(";") if cookie and not t else ():
            if c.strip().startswith("solo_session="):
                t = c.split("=", 1)[1]
        return t.strip()

    def send_body(self, body, ctype, status=200, extra=()):
        if not isinstance(body, bytes):
            body = body.encode("utf-8")
        self.send_response(status)
        for h in (("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-store")) + tuple(extra):
            self.send_header(*h)
        self.end_headers()
        self.wfile.write(body)

    # log_viewer_api.py answers with these two
    def _send_json(self, data, status_code=200, cookie=None):
        self.send_body(json.dumps(data), "application/json; charset=utf-8", status_code,
                       (("Access-Control-Allow-Origin", "*"),))

    def _send_error(self, message, status_code=400):
        self._send_json({"error": True, "message": message}, status_code)

    def check_login(self, cookie):
        try:
            busy = auth.ask(self.token(cookie))
        except auth.ControllerAway:
            raise Refused("The controller did not answer the password check.", 503)
        return busy

    def do_GET(self):
        self.guarded(self.get)

    def do_POST(self):
        self.guarded(self.post)

    def guarded(self, fn):
        try:
            fn(urlparse(self.path).path)
        except Refused as e:
            self._send_error(e.args[0], e.status)
        except auth.NoLogin:
            self._send_error("Authentication required.", 401)
        except socket.error:
            pass                    # the browser went away
        except Exception as e:
            print("[!] %s: %s: %s" % (self.path.split("?")[0], type(e).__name__, e))
            try:
                self._send_error(str(e) or "Error", 500)
            except socket.error:
                pass

    def get(self, path):
        q = parse_qs(urlparse(self.path).query)
        if not path.startswith("/api/"):
            # sent on only when something answers there: after a Full Install the website is away for a while
            if controller_keep.site_answers():
                self.send_body("", "text/html", 302, (("Location", SITE),))
            else:
                self.send_body(ELSEWHERE, "text/html; charset=utf-8")
            return
        if path in PUBLIC:
            self._send_json(PUBLIC[path](q))
            return
        self.check_login(True)
        if path.startswith("/api/logviewer/"):
            need(log_viewer_api, "The log viewer").handle(self, path, q)
        elif path == "/api/logs/download":
            name, body = flash_mgr.build_log_bundle(version=version_mgr.get_version_info().get("version"))
            self.send_body(body, "application/zip", extra=(("Content-Disposition", 'attachment; filename="%s"' % name),))
        elif path == "/api/params/export":          # the list the whole Utility kept here: the controller takes it over
            try:
                with open(os.path.join(HERE, "solo.param")) as f:
                    self.send_body(f.read(), "text/plain")
            except IOError:
                raise Refused("Endpoint not found", 404)
        elif path in GET:
            self._send_json(GET[path](q))
        else:
            raise Refused("Endpoint not found", 404)

    def post(self, path):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise Refused("Too much data.", 413)
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            body = json.loads(raw.decode("utf-8", "ignore")) if raw else {}
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if path == "/api/pair/start":               # as before: pairing needs no login
            self._send_json(said(pair_mgr.pair_engine.start_pairing(body.get("ssid", ""), body.get("password", ""))))
            return
        there = self.check_login(False)             # a change never goes by the cookie alone
        if path not in POST:
            raise Refused("Endpoint not found", 404)
        if path in WHILE_ARMED and is_armed():
            raise Refused("SAFETY INTERLOCK: " + WHILE_ARMED[path], 403)
        if path in NOT_BUSY_FIRST:
            b = busy_now() or there
            if b:
                raise Refused("%s. Wait until it has finished." % b, 409)
        self._send_json(POST[path](body))


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_up():
    """What the whole Utility did at its start, for the parts that stayed here."""
    cockpit_mgr.mav_client.start()          # only listens while someone asks if the Solo is armed
    try:                                    # before a parked Cube update: older shipped files in /log/firmware
        for name in flash_mgr.refresh_firmware_store(os.path.join(HERE, "shipped_firmware")):
            print("[firmware] /log/firmware/%s replaced with this version's copy" % name)
    except Exception as e:
        print("[!] could not refresh /log/firmware: %s" % e)
    if gimbal_update is not None and gimbal_update.recover_on_startup():
        print("[gimbal] unfinished gimbal update found: putting MNT1_TYPE back in the background")
    if flash_mgr.flash_engine.start_pending_cube_flash():
        print("[flash] parked Cube update found: it starts in %d s" % flash_mgr.PENDING_CUBE_START_DELAY)
    controller_keep.start(is_armed)
    # The controller's link to the home Wi-Fi ends when the Solo arms. wifi_mgr takes it for possible until
    # it has looked; look once, so that the telemetry link may rest when nobody uses this
    cockpit_mgr.add_keepalive(lambda: bool(getattr(wifi_mgr, "_STATION_MAYBE_ACTIVE", False)))
    wifi_mgr.start_arm_interlock(lambda: cockpit_mgr.is_vehicle_armed(wake=False))
    for delay in (20, 40, 120, 300):
        time.sleep(delay)
        if not getattr(wifi_mgr, "_STATION_MAYBE_ACTIVE", False) or \
                wifi_mgr.get_wifi_status().get("controller_online", True) is not False:
            return


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else PORT
    while True:
        try:
            server = Server(("0.0.0.0", port), Handler)
            break
        except socket.error as e:
            print("[!] port %d: %s" % (port, e))
            time.sleep(2)

    def start():
        try:
            start_up()
        except Exception as e:
            print("[!] start-up: %s: %s" % (type(e).__name__, e))
    t = threading.Thread(target=start)
    t.daemon = True
    t.start()
    print("[*] the Solo's part of Solo Web Utility %s on port %d; the website is %s" % (version_mgr.get_version(), port, SITE))
    server.serve_forever()


if __name__ == "__main__":
    main()
