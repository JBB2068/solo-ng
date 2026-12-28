# /opt/solo-openipc/bin/swu_service.py  (stock Python 2.7; also runs on Python 3 for the PC tests)
#
# What the parts of Solo Web Utility that run on this controller share (site_server.py,
# param_server.py, cockpit_server.py): loading the Utility's own files from lib/swu, asking each
# other and the Solo, and the plumbing of a web request. web_front sends the browser's requests here.
import json
import os
import re
import socket
import sys
import time
import types

try:
    from http.client import HTTPConnection, HTTPException
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn
    from urllib.parse import parse_qs, urlparse
except ImportError:
    from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer
    from httplib import HTTPConnection, HTTPException
    from SocketServer import ThreadingMixIn
    from urlparse import parse_qs, urlparse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOLO = os.environ.get("SWU_SOLO", "10.1.1.10:80")       # the PC tests have it elsewhere
SITE = os.environ.get("SWU_SITE", "127.0.0.1:8094")     # site_server.py: the login
CUBE_JOBS = os.environ.get("SWU_CUBE_JOBS", "127.0.0.1:8092")       # param_server.py
MAX_BODY = 2 * 1024 * 1024
MAX_LINE = 16384
NO_SOLO = "The Solo is not answering."
NO_SITE = "The controller's web pages are still starting."
REASONS = {200: "OK", 302: "Found", 304: "Not Modified", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
           404: "Not Found", 409: "Conflict", 413: "Payload Too Large", 429: "Too Many Requests",
           500: "Internal Server Error", 503: "Service Unavailable"}


def log(msg):
    if not isinstance(msg, str):        # Python 2 unicode: stdout is a plain file
        msg = msg.encode("utf-8")
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def load(name, data):
    """One of the Utility's files from lib/swu. It keeps its parameter list beside __file__:
    that is data here, not the program folder."""
    path = os.path.join(BASE, "lib", "swu", name + ".py")
    m = types.ModuleType(name)
    m.__file__ = os.path.join(data, name + ".py")
    with open(path, "rb") as f:
        exec(compile(f.read(), path, "exec"), m.__dict__)
    sys.modules[name] = m
    return m


class SoloAway(Exception):
    pass


def ask(server, path, token, timeout=5):
    """GET from "address:port" -> (status, body). SoloAway when it doesn't answer."""
    host, port = server.split(":")
    c = HTTPConnection(host, int(port), timeout=timeout)
    try:
        c.request("GET", path, headers={"X-Auth-Token": token})
        r = c.getresponse()
        return r.status, r.read()
    except (HTTPException, socket.error):
        raise SoloAway()
    finally:
        c.close()


def ask_solo(path, token, timeout=5):
    return ask(SOLO, path, token, timeout)


def login_ok(token):
    """Is this login good? site_server.py knows."""
    try:
        status, body = ask(SITE, "/api/auth/check", token, 5)
        return status == 200 and bool(json.loads(body.decode("utf-8"))["authenticated"])
    except (SoloAway, ValueError, KeyError, TypeError):
        raise SoloAway(NO_SITE)


def solo_busy():
    """What the Solo does that nothing else may disturb (updating the Cube, the gimbal...), or None."""
    status, body = ask_solo("/api/busy", "")
    if status == 404:
        return None
    try:
        return json.loads(body.decode("utf-8"))["busy"]
    except (ValueError, KeyError, TypeError):
        raise SoloAway()


def solo_says(path, token, key):
    """One true / false value from one of the Utility's JSON answers; False if it has no such page."""
    status, body = ask_solo(path, token)
    if status == 404:
        return False
    try:
        return bool(json.loads(body.decode("utf-8"))[key])
    except (ValueError, KeyError, TypeError):
        raise SoloAway()


class Headers(dict):
    def get(self, name, default=None):
        return dict.get(self, name.lower(), default)


class ServiceHandler(BaseHTTPRequestHandler):
    """A service fills in get(), post() and logged_in(token, path, read)."""
    wbufsize = 16384            # one write for the whole answer

    def log_message(self, *a):
        pass

    # Python's own reading and writing of the headers costs more than everything else in a small
    # request, and the Cockpit makes 10 a second.
    def parse_request(self):
        line = self.raw_requestline.decode("iso-8859-1").split()
        if len(line) != 3 or not line[2].startswith("HTTP/"):
            self.close_connection = True
            return False
        self.command, self.path, self.request_version = str(line[0]), str(line[1]), str(line[2])
        self.requestline, self.close_connection, self.headers = " ".join(line), True, Headers()
        for _ in range(100):
            h = self.rfile.readline(MAX_LINE)
            if h in (b"\r\n", b"\n"):
                return True
            k, colon, v = h.decode("iso-8859-1").partition(":")
            if not colon or not h.endswith(b"\n"):
                break
            self.headers.setdefault(str(k).strip().lower(), str(v).strip())
        return False

    def send(self, body, status=200, ctype="application/json; charset=utf-8", extra=()):
        if not isinstance(body, bytes):
            body = body.encode("utf-8")
        head = ["HTTP/1.0 %d %s" % (status, REASONS.get(status, "")), "Content-Type: " + ctype,
                "Content-Length: %d" % len(body)] + ["%s: %s" % h for h in extra]
        self.wfile.write(("\r\n".join(head) + "\r\n\r\n").encode("iso-8859-1") + body)

    def send_file(self, path, size, ctype, extra=()):
        """A file in pieces: the biggest is 3.5 MB."""
        head = ["HTTP/1.0 200 OK", "Content-Type: " + ctype, "Content-Length: %d" % size] + ["%s: %s" % h for h in extra]
        with open(path, "rb") as f:
            self.wfile.write(("\r\n".join(head) + "\r\n\r\n").encode("iso-8859-1"))
            for part in iter(lambda: f.read(32768), b""):
                self.wfile.write(part)

    def answer(self, data, status=200, cookie=None):
        self.send(json.dumps(data), status, extra=(
            ("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
            ("Access-Control-Allow-Headers", "Content-Type, X-Auth-Token, Authorization")) +
            ((("Set-Cookie", cookie),) if cookie else ()))

    def refuse(self, message, status=400):
        self.answer({"error": True, "message": message}, status)

    def token(self, query, cookie):
        """As the Utility finds it: ?token=, the headers, and for reading only the cookie."""
        t = query.get("token", [""])[0].strip() or self.headers.get("X-Auth-Token") or \
            self.headers.get("Authorization") or ""
        if t.lower().startswith("bearer "):
            t = t[7:]
        if not t and cookie:
            for c in (self.headers.get("Cookie") or "").split(";"):
                if c.strip().startswith("solo_session="):
                    t = c.split("=", 1)[1]
                    break
        t = t.strip()
        return t if re.match(r"^[A-Za-z0-9_.~+/=-]{1,200}$", t) else ""

    def do_GET(self):
        self.handle_request(self.get, True)

    def do_POST(self):
        self.handle_request(self.post, False)

    def handle_request(self, fn, read):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        token = self.token(query, read)
        # read the body first: a refusal sent before it has arrived would get lost
        body = None
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n > MAX_BODY:
            self.refuse("Too much data.", 413)
            return
        if n > 0:
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8", "ignore"))
            except ValueError:
                pass
        if not isinstance(body, dict):
            body = {}
        try:
            if not self.logged_in(token, url.path, read):
                self.refuse("Authentication required.", 401)
                return
            fn(url.path, query, body, token)
        except SoloAway as e:
            self.refuse(str(e) or NO_SOLO, 503)
        except socket.error:
            pass                # the browser went away
        except Exception as e:
            log("%s: %s: %s" % (url.path, type(e).__name__, e))
            self.refuse(str(e) or "Error", 500)


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
