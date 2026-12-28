#!/usr/bin/env python
# /opt/solo-openipc/bin/site_server.py  (stock Python 2.7; also runs on Python 3 for the PC tests)
#
# Solo Web Utility's pages and its login, on the controller instead of on the Solo (docs/site-server.md).
# web_front (10.1.1.1:80) sends everything here that has no service of its own.
#
#   Pages      share/site/, the Utility's own static files (make-drone-package.py). They open with the Solo off
#   Login      lib/swu/auth.py, the Utility's own file. This is the only login: param_server.py,
#              cockpit_server.py, cockpit_video and the Solo's part ask here if a login is good.
#              Password and logins: /log/solo-openipc/site/. The first time, the password of the
#              Utility on the Solo is taken over
#   Status     the Solo's own answer, or "not online" when it doesn't give one
#   Buttons    the Controller page: /usr/bin/extSettings.conf on the Solo, read and written over ssh
#              (solo_holds.py), with the Utility's own controller_mgr.py
#
# Started by mode_watch.py in stock mode, also without a Solo.
import json
import mimetypes
import os
import threading
import time

import solo_holds
from swu_service import BASE, CUBE_JOBS, Server, ServiceHandler, SoloAway, ask, ask_solo, load, log

env = os.environ.get            # the PC tests run it elsewhere
PORT = int(env("SITE_PORT", "8094"))
DATA = env("SITE_DATA", "/log/solo-openipc/site")
PAGES = env("SITE_PAGES", os.path.join(BASE, "share", "site"))
HOME = env("SITE_HOME", "http://10.1.1.1/")
EXT_CONF = solo_holds.EXT_CONF
STATUS_KEEP_S = 2.0
COOKIE = "solo_session=%s; Path=/; Max-Age=86400; HttpOnly; SameSite=Strict"

# What phones and PCs ask for to see if a Wi-Fi needs a login page: the Utility sends them to its first page.
PROBES = ("/hotspot-detect.html", "/library/test/success.html", "/captiveportal.html", "/success.html", "/bag",
          "/generate_204", "/gen_204", "/mobile/status.php", "/check_network_status.txt", "/ncsi.txt",
          "/connecttest.txt", "/msftconnecttest/redirect", "/msftncsi.txt", "/canonical.html", "/success.txt")
PUBLIC = ("/api/status", "/api/version", "/api/auth/check", "/api/site/login", "/api/auth/login")
VIEWER = "/sololink_viewer.apk"         # kept as .apk.bin, as in the Utility
TYPES = {".js": "application/javascript", ".css": "text/css", ".html": "text/html", ".pdf": "application/pdf",
         ".png": "image/png", ".json": "application/json", ".svg": "image/svg+xml"}


def version():
    try:
        with open(os.path.join(PAGES, "version.json")) as f:
            return json.load(f)
    except (IOError, ValueError):
        return {"version": "?", "iteration": 1, "changelog": []}


# ------------------------------------------------------------------------ the Solo's state
class Status(object):
    """The page asks every few seconds, from every open browser: one question to the Solo for all."""

    def __init__(self):
        self.lock, self.at, self.last = threading.Lock(), 0.0, {}

    def get(self):
        with self.lock:
            if not 0 <= time.time() - self.at < STATUS_KEEP_S:
                self.last = self.ask()
                self.at = time.time()
            return dict(self.last)

    def ask(self):
        try:
            code, body = ask_solo("/api/status", "", 5)
            d = json.loads(body.decode("utf-8")) if code == 200 else None
        except (SoloAway, ValueError):
            d = None
        v = version()
        if not isinstance(d, dict):
            d = {"copter_online": False, "controller_online": False, "paired": False, "status_text": "Not Connected",
                 "pixhawk_version": "", "disk_free_mb": 0, "armed": False}
        else:
            # The Solo's part before 2.0 was the whole Utility, with a login of its own
            d["solo_part_old"] = d.get("part") != "solo"
        d.update(utility_version=v.get("version"), iteration=v.get("iteration", 1),
                 server_time=time.strftime("%Y-%m-%d %H:%M:%S"))
        return d


status = Status()


# ------------------------------------------------------------------------ the first time
def take_over_password():
    """The password people chose for the Utility on the Solo stays their password. Asked until the
    Solo has answered once. One set here meanwhile wins."""
    done = os.path.join(DATA, "taken-over")
    while not os.path.exists(done):
        try:
            text = solo_holds.run("cat /log/SoloWebUtility2/auth.json 2>/dev/null || "
                                  "cat /usr/bin/SoloWebUtility2/auth.json 2>/dev/null; true")
            if not isinstance(text, str):
                text = text.decode("utf-8")
        except solo_holds.SoloError:
            time.sleep(20)
            continue
        try:
            d = json.loads(text) if text.strip() else {}
        except ValueError:
            d = {}
        if d.get("password_hash") and d.get("salt") and not d.get("is_default", True) and auth.is_default_password():
            auth.save_auth_data(d)
            auth.clear_sessions()
            log("the Utility's password on the Solo is the password here now")
        open(done, "w").close()


# --------------------------------------------------------------------- controller buttons
def ext_settings():
    try:
        text = solo_holds.run("cat " + EXT_CONF)
        text = text if isinstance(text, str) else text.decode("utf-8", "replace")
        live = "[extFunctions]" in text
    except solo_holds.SoloError:
        text, live = "", False
    saved = os.path.join(DATA, "extSettings.conf")
    if live:
        with open(saved, "w") as f:
            f.write(text)
    elif os.path.exists(saved):
        with open(saved) as f:
            text = f.read()
    else:
        text = controller_mgr.DEFAULT_EXT_SETTINGS_CONF
    d = controller_mgr.parse_ext_settings(text)
    d.update(is_live=live, is_native=True, solo_connected=live)
    return d


def save_ext_settings(body):
    if body.get("raw_text"):
        text = body["raw_text"]
    elif body.get("mappings"):
        text = controller_mgr.build_config_text(body["mappings"], body.get("timeOffsetHrs", "None"))
    else:
        return {"success": False, "error": "No configuration data provided.", "message": "No configuration data provided."}
    return put_ext_settings(text)


def put_ext_settings(text):
    if not isinstance(text, bytes):
        text = text.encode("utf-8")
    text = text.replace(b"\r\n", b"\n")
    if b"[extFunctions]" not in text:
        m = "The text has no [extFunctions] section. Nothing was changed."
        return {"success": False, "error": m, "message": m}
    try:
        # the Utility's own backups: .backup and one with the time
        solo_holds.run("[ ! -e {f} ] || {{ cp {f} {f}.backup; cp {f} {f}.{t}; }}; cat > {f}.new && chmod 755 {f}.new "
                       "&& sync && mv {f}.new {f} && sync".format(f=EXT_CONF, t=time.strftime("%Y%m%d_%H%M%S")), text)
    except solo_holds.SoloError as e:
        m = "The Solo did not take the settings: %s" % e
        return {"success": False, "error": m, "message": m}
    log("controller buttons saved on the Solo")
    return {"success": True, "remote_saved": True, "is_native": True,
            "message": "Saved on the Solo. Takes effect immediately!"}


# ----------------------------------------------------------------------------- requests
def cube_busy():
    """What param_server.py is doing with the Cube, or None."""
    try:
        code, body = ask(CUBE_JOBS, "/api/cube/busy", "", 3)
        return json.loads(body.decode("utf-8")).get("busy") if code == 200 else None
    except (SoloAway, ValueError):
        return None


class Handler(ServiceHandler):
    def logged_in(self, token, path, read):
        return not path.startswith("/api/") or path in PUBLIC or auth.validate_session(token)

    def get(self, path, query, body, token):
        if not path.startswith("/api/"):
            self.page(path)
        elif path == "/api/status":
            self.answer(status.get())
        elif path == "/api/version":
            self.answer(version())
        elif path == "/api/auth/check":
            ok = auth.validate_session(token)
            self.answer({"authenticated": ok, "default_password": auth.is_default_password() if ok else None})
        elif path == "/api/site/login":         # for the Solo's part: is this login good, may it touch the Cube?
            ok = auth.validate_session(token)
            self.answer({"authenticated": ok, "busy": cube_busy() if ok else None})
        elif path == "/api/controller/definitions":
            self.answer(controller_mgr.get_definitions())
        elif path == "/api/controller/config":
            self.answer(ext_settings())
        else:
            self.refuse("Endpoint not found", 404)

    def post(self, path, query, body, token):
        if path == "/api/auth/login":
            self.login(body)
        elif path == "/api/auth/logout":
            auth.invalidate_session(token)
            self.answer({"success": True, "message": "Logged out."})
        elif path == "/api/auth/change-password":
            ok, msg = auth.change_password(body.get("old_password", ""), body.get("new_password", ""))
            if ok:
                t = auth.create_session()
                self.answer({"success": True, "token": t, "message": msg}, cookie=COOKIE % t)
            else:
                self.refuse(msg)
        elif path == "/api/controller/config":
            self.answer(save_ext_settings(body))
        elif path == "/api/controller/reset":
            self.answer(put_ext_settings(controller_mgr.DEFAULT_EXT_SETTINGS_CONF))
        elif path == "/api/video/restart":      # cockpit_video sends what there is: nothing to restart
            self.answer({"success": True, "message": "Video stream reconnecting..."})
        else:
            self.refuse("Endpoint not found", 404)

    def login(self, body):
        # everyone comes through web_front, so wrong passwords count for all browsers together
        wait = auth.login_wait_seconds("web")
        if wait > 0:
            self.refuse("Too many wrong passwords. Try again in %d seconds." % wait, 429)
            return
        if not auth.verify_password(body.get("password") or ""):
            auth.record_login_failure("web")
            self.refuse("Invalid password.", 401)
            return
        auth.record_login_success("web")
        t = auth.create_session()
        self.answer({"success": True, "token": t, "default_password": auth.is_default_password(),
                     "message": "Login successful."}, cookie=COOKIE % t)

    # ---------------------------------------------------------------------- pages
    def page(self, path):
        if path.lower() in PROBES:
            self.send("", 302, "text/html", (("Location", HOME), ("Cache-Control", "no-store")))
            return
        extra = []
        name = path.lstrip("/")
        if path == VIEWER:
            name, ctype = "sololink_viewer.apk.bin", "application/vnd.android.package-archive"
            extra.append(("Content-Disposition", 'attachment; filename="sololink_viewer.apk"'))
        else:
            if name.startswith("static/"):
                name = name[7:]
            ctype = None
        root = os.path.realpath(PAGES)
        f = os.path.realpath(os.path.join(root, name))
        if not f.startswith(root + os.sep) or not os.path.isfile(f):
            if path == VIEWER:
                self.refuse("SoloLink Viewer app is not included in this installation.", 404)
                return
            f = os.path.join(root, "index.html")        # as the Utility: an unknown address is the first page
        if ctype is None:
            ctype = TYPES.get(os.path.splitext(f)[1].lower()) or mimetypes.guess_type(f)[0] or "application/octet-stream"
        st = os.stat(f)
        tag = '"%x-%x"' % (int(st.st_mtime), st.st_size)
        extra += [("Cache-Control", "no-cache"), ("ETag", tag)]         # asked again each time, sent only when changed
        if self.headers.get("If-None-Match") == tag:
            self.send("", 304, ctype, extra)
            return
        self.send_file(f, st.st_size, ctype, extra)


if __name__ == "__main__":
    os.nice(10)                 # the sticks and the video go first
    if not os.path.isdir(DATA):
        os.makedirs(DATA)
    os.chmod(DATA, 0o700)
    auth, controller_mgr = load("auth", DATA), load("controller_mgr", DATA)
    if env("SITE_TAKE_OVER", "1") == "1":
        t = threading.Thread(target=take_over_password)
        t.daemon = True
        t.start()
    server = Server(("127.0.0.1", PORT), Handler)
    log("site_server on 127.0.0.1:%d, pages %s %s" % (PORT, PAGES, version().get("version")))
    server.serve_forever()
