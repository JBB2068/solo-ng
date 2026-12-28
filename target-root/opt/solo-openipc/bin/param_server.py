#!/usr/bin/env python
# /opt/solo-openipc/bin/param_server.py  (stock Python 2.7; also runs on Python 3 for the PC tests)
#
# Solo Web Utility's jobs on the Cube, on the controller instead of on the Solo: parameters,
# presets, calibration and restoring all default parameters (docs/param-server.md). web_front sends
# those requests here; the pages stay the same. lib/swu/ holds the Utility's own param_mgr.py,
# presets.py, calib_mgr.py and param_reset.py, unchanged. Here are only the web requests.
#
#   Login      site_server.py is asked about every request
#   Cube       over the Wi-Fi, UDP 10.1.1.10:14560, as one more telemetry client of the Solo, only
#              while something runs
#   List       /log/solo-openipc/params/solo.param. The first time it is taken over from the Solo
#   One job    at a time, and none while the Solo updates the Cube or the gimbal. The Solo asks
#              site_server.py, and that this one (/api/cube/busy), before it starts such an update
#
# Started by mode_watch.py in stock mode once a Solo is paired (PARAM_SERVER=1).
import importlib
import os
import threading
import time

from swu_service import Server, ServiceHandler, SoloAway, ask_solo, load, log, login_ok, solo_busy, SOLO

env = os.environ.get            # the PC tests run it elsewhere
PORT = int(env("PARAM_PORT", "8092"))
CUBE = env("PARAM_CUBE", "udpout:10.1.1.10:14560")
DATA = env("PARAM_DATA", "/log/solo-openipc/params")
OS_VERSION = env("PARAM_OS_VERSION", "/VERSION")
LOGIN_KEEP_S = 5.0              # the progress bar asks 5 times a second: don't ask each time

CUBE_WORK = threading.Lock()    # one job at a time on the Cube
BUSY = "Another parameter job is running. Wait until it has finished."


class LazyMavutil(object):
    """pymavlink's mavutil, loaded at its first use: it takes 7 MB on Open Solo 4.0.0 and 13 MB
    on 4.1.0, and most of the time nobody has a parameter page open."""

    def __getattr__(self, name):
        return getattr(importlib.import_module("pymavlink.mavutil"), name)


def lazy_pymavlink():
    """Have "from pymavlink import mavutil" in lib/swu give the lazy one. False: no pymavlink."""
    try:
        import pymavlink            # only the package: next to nothing
    except ImportError:
        return False
    d = os.path.dirname(pymavlink.__file__)
    if not (os.path.exists(os.path.join(d, "mavutil.py")) or os.path.exists(os.path.join(d, "mavutil.pyc"))):
        return False
    pymavlink.mavutil = LazyMavutil()
    return True


def mavlink2_solo():
    """Open Solo 4.1.0 or later: the Solo talks MAVLink 2 to the Cube (SERIAL1_PROTOCOL 2)."""
    try:
        with open(OS_VERSION) as f:
            return [int(n) for n in f.readline().split("-")[0].split(".")] >= [4, 1]
    except (IOError, ValueError):
        return False


def solo_essentials(base):
    """The link settings the reset puts back. Open Solo 4.1.0 and later: MAVLink 2 on SERIAL1, as the Cube's
    own defaults there have it. Before 4.1.0 MAVLink 1 (param_reset.py, unchanged)."""
    if not mavlink2_solo():
        return list(base)
    return [(n, 2 if n == "SERIAL1_PROTOCOL" else v) for n, v in base]


def long_job():
    """A calibration or the reset: they go on after their request was answered. Text, or None."""
    if calib.calib_engine.is_running:
        return "A calibration is running"
    if param_reset.job.is_running():
        return "All parameters are being reset to defaults"
    return None


class Handler(ServiceHandler):
    logins = {}                 # token -> when site_server last said yes

    def logged_in(self, token, path, read):
        if path == "/api/cube/busy":
            return True         # only site_server.py can ask it: web_front doesn't pass it on
        if not token:
            return False
        now = time.time()
        if read and path.endswith("status") and 0 <= now - self.logins.get(token, 0) < LOGIN_KEEP_S:
            return True
        ok = login_ok(token)
        if len(self.logins) > 50:
            self.logins.clear()
        if ok:
            self.logins[token] = now
        else:
            self.logins.pop(token, None)
        return ok

    # ------------------------------------------------------------------ reading
    def get(self, path, query, body, token):
        if path == "/api/params":
            take_over_list(token)
            found = param_mgr.mgr.search_params(query.get("q", [""])[0])
            self.answer({"count": len(found), "total": len(param_mgr.mgr.params), "params": found})
        elif path == "/api/params/presets":
            self.answer({"presets": presets.get_all_presets()})
        elif path in ("/api/params/fetch-status", "/api/parameters/fetch-status"):
            self.answer(param_mgr.fetch_progress.get_status())
        elif path == "/api/params/export":
            take_over_list(token)
            self.send(param_mgr.mgr.export_param_string(), 200, "text/plain",
                      (("Content-Disposition", 'attachment; filename="solo.param"'),))
        elif path == "/api/calib/status":
            self.answer(calib.calib_engine.get_state())
        elif path == "/api/params/reset-defaults/status":
            self.answer(param_reset.job.get_status())
        elif path == "/api/params/reset-defaults/backup":
            f = param_reset.latest_backup_path()
            if not f:
                self.refuse("No parameter backup has been saved yet.", 404)
                return
            self.send_file(f, os.path.getsize(f), "text/plain",
                           (("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(f)),))
        elif path == "/api/cube/busy":
            b = long_job()
            if b is None and not CUBE_WORK.acquire(False):
                b = "Parameters are being read or written"
            elif b is None:
                CUBE_WORK.release()
            self.answer({"busy": b})
        else:
            self.refuse("Endpoint not found", 404)

    # ----------------------------------------------------------------- changing
    def post(self, path, query, body, token):
        job = {"/api/params/save": self.save, "/api/params/apply-preset": self.apply_preset,
               "/api/params/import": self.load_file, "/api/params/fetch-live": self.fetch,
               "/api/params/reset-defaults": self.reset, "/api/calib/imu/start": self.calib_imu,
               "/api/calib/compass/start": self.calib_compass, "/api/calib/reboot": self.calib_reboot}.get(path)
        if path in ("/api/calib/imu/continue", "/api/calib/cancel"):        # part of a running one
            e = calib.calib_engine
            self.answer(*self.result(*(e.continue_imu() if path.endswith("continue") else e.cancel(endpoint=CUBE))))
            return
        if job is None:
            self.refuse("Endpoint not found", 404)
            return
        b = solo_busy()
        if b:
            self.refuse(b + ". Wait until it has finished.", 409)
            return
        if not CUBE_WORK.acquire(False):
            self.refuse(BUSY, 409)
            return
        try:
            b = long_job()
            if b:
                self.refuse(b + ". Wait until it has finished.", 409)
                return
            take_over_list(token)
            t = time.time()
            answer, status = job(body)
        finally:
            CUBE_WORK.release()
        log("%s: %d in %.1f s: %s" % (path[12:], status, time.time() - t, answer["message"][:200]))
        self.answer(answer, status)

    def result(self, ok, msg):
        return ({"success": True, "message": msg}, 200) if ok else ({"error": True, "message": msg}, 400)

    def save(self, body):
        values = body.get("params") or {}
        if not values and body.get("name"):
            values = {body["name"]: body.get("value")}
        if not values or not isinstance(values, dict):
            return self.result(False, "No parameters provided to save.")
        return self.result(*param_mgr.mgr.set_batch_params(values))

    def fetch(self, body):
        ok, msg = param_mgr.mgr.fetch_live_mavlink()
        return self.result(ok, msg if ok else "MAVLink fetch failed: " + msg)

    # These three and the reset go on by themselves; the page asks for their status.
    def calib_imu(self, body):
        return self.result(*calib.calib_engine.start_imu(endpoint=CUBE))

    def calib_compass(self, body):
        return self.result(*calib.calib_engine.start_compass(wait_completion=body.get("wait_completion", True), endpoint=CUBE))

    def calib_reboot(self, body):
        return self.result(*calib.calib_engine.start_reboot(endpoint=CUBE))

    def reset(self, body):
        param_reset.SOLO_ESSENTIALS = solo_essentials(ESSENTIALS)
        return self.result(*param_reset.job.start(confirm=body.get("confirm"), endpoint=CUBE))

    def load_file(self, body):
        # into the list only, not to the Cube (as the Utility)
        tmp = os.path.join(DATA, "import.param")
        content = body.get("content", "")
        with open(tmp, "wb") as f:
            f.write(content.encode("utf-8"))
        try:
            return self.result(*param_mgr.mgr.load_from_file(tmp))
        finally:
            os.remove(tmp)

    def apply_preset(self, body):
        pid = body.get("preset_id", "")
        preset = presets.get_preset(pid)
        if not preset:
            return {"error": True, "message": "Preset '%s' not found." % pid}, 404
        params, err = presets.build_params(preset, body.get("choices"))
        if err:
            return self.result(False, "Preset '%s': %s" % (preset["name"], err))
        if mavlink2_solo():
            # Open Solo 4.1.0: MAVLink 2 on every port (the Cube's own defaults there). presets.py only knows 1.
            for name in params:
                if name.startswith("SERIAL") and name.endswith("_PROTOCOL") and params[name] == 1:
                    params[name] = 2
        # channels that already carry an option this preset keeps on one channel only, and the
        # Solo's own link parameters (never written, only checked)
        live = param_mgr.mgr.read_live(presets.aux_option_names(preset) + sorted(presets.PROTECTED_PARAMS))
        params.update(presets.clear_other_aux(preset, params, live))
        link = dict(live)
        if mavlink2_solo() and link.get("SERIAL1_PROTOCOL") == 2:
            del link["SERIAL1_PROTOCOL"]        # right there; presets.py only knows MAVLink 1
        warnings = presets.link_warnings(link)
        param_mgr.mgr.last_batch_result = {}
        ok, msg = param_mgr.mgr.set_batch_params(params)
        done = param_mgr.mgr.last_batch_result or {}
        if warnings:
            msg += " WARNING: " + "; ".join(warnings) + \
                ". Fix it in the parameter list, or the Solo Controller will not see the Cube."
        msg = "Preset '%s': %s" % (preset["name"], msg)
        if ok:
            return {"success": True, "message": msg, "preset_id": pid, "params": done.get("confirmed", params)}, 200
        return {"error": True, "message": msg, "preset_id": pid, "params": done.get("confirmed", {}),
                "failed": done.get("failed", {})}, 400


TAKE = threading.Lock()


def take_over_list(token):
    """The first time: the list the Utility on the Solo last read from the Cube, instead of
    param_mgr's built-in example values. With the Solo off: next time."""
    done = os.path.join(DATA, "taken-over")
    with TAKE:
        if os.path.exists(done):
            return
        try:
            status, text = ask_solo("/api/params/export", token)
        except SoloAway:
            return
        if status == 404:               # nothing was ever saved there
            open(done, "w").close()
        if status != 200 or len(text) < 100:
            return
        tmp = os.path.join(DATA, "from-solo.param")
        with open(tmp, "wb") as f:
            f.write(text)
        ok, msg = param_mgr.mgr.load_from_file(tmp)
        os.remove(tmp)
        if ok:
            param_mgr.mgr.save_to_file(param_mgr.DEFAULT_PARAM_FILE)
            open(done, "w").close()
            log("parameter list taken over from the Solo: %s" % msg)


if __name__ == "__main__":
    os.nice(15)                 # the sticks, the video and the web pages go first
    if not os.path.isdir(DATA):
        os.makedirs(DATA)
    have_mavlink = lazy_pymavlink()
    # first: the others ask it which MAVLink version the Open Solo here needs
    load("version_mgr", DATA).OPEN_SOLO_VERSION_FILE = OS_VERSION
    param_mgr, presets = load("param_mgr", DATA), load("presets", DATA)
    # Only this one. The Utility's other addresses are for programs on the Solo itself: here, one
    # of them is telem_ctrl's own port, and listening on it would take the telemetry away.
    param_mgr.SOLO_MAVLINK_ENDPOINTS = [CUBE]
    calib = load("calib_mgr", DATA)
    calib.get_default_endpoints = lambda: [CUBE]
    param_reset = load("param_reset", DATA)
    param_reset.backup_dir = lambda: os.path.join(DATA, "backups")
    ESSENTIALS = list(param_reset.SOLO_ESSENTIALS)
    if not have_mavlink:
        # then param_mgr would "save" to the list only
        log("no pymavlink on this controller: no parameters, no calibration")
        while True:
            time.sleep(3600)
    server = Server(("127.0.0.1", PORT), Handler)
    log("param_server on 127.0.0.1:%d, the Solo at %s, the Cube at %s" % (PORT, SOLO, CUBE))
    server.serve_forever()
