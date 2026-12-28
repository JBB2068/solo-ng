#!/usr/bin/env python3
# Tests for web_front (PC, Linux).   python3 test_web_front.py ./web_front
# A made-up Solo (Python's own HTTP server, as the real Utility uses) answers behind it.
import hashlib
import http.client
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BIN = sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "./web_front"
PORT, SOLO, PARAMS, COCKPIT, SITE = 18080, 18010, 18092, 18093, 18094
BIG = os.urandom(3500000)
HTML = {"Accept": "text/html,application/xhtml+xml"}


class Solo(BaseHTTPRequestHandler):
    seen, streams_ended = [], 0

    def log_message(self, *a):
        pass

    def answer(self, body, code=200, extra=()):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Solo.seen.append((self.path, dict(self.headers)))
        if self.path == "/big":
            self.answer(BIG)
        elif self.path == "/slow":
            time.sleep(3)
            self.answer(b"late")
        elif self.path == "/stream":
            self.send_response(200)
            self.end_headers()
            try:
                while True:
                    self.wfile.write(b"x" * 1000)
                    time.sleep(0.02)
            except OSError:
                Solo.streams_ended += 1
        elif self.path == "/gone":
            self.answer(b"nope", 401)
        else:
            self.answer(b"page " + self.path.encode(), extra=[("Set-Cookie", "solo_session=abc; HttpOnly")])

    def do_POST(self):
        b = self.rfile.read(int(self.headers["Content-Length"]))
        self.answer(hashlib.md5(b).hexdigest().encode())


def get(path, headers={}, method="GET", body=None, timeout=10):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        c.request(method, path, body, headers)
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        c.close()


class Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mode = tempfile.mktemp()
        cls.p = subprocess.Popen([BIN, "--listen", "127.0.0.1", "--port", str(PORT), "--solo", "127.0.0.1:%d" % SOLO,
                                  "--params", str(PARAMS), "--cockpit", str(COCKPIT), "--site", str(SITE),
                                  "--mode-file", cls.mode], stdout=subprocess.DEVNULL)
        time.sleep(0.4)

    @classmethod
    def tearDownClass(cls):
        cls.p.terminate()
        assert cls.p.wait(5) == 0, "bad exit"

    def setUp(self):
        Solo.seen = []
        self.srv = []
        for port in () if "away" in self._testMethodName else (SITE, SOLO):     # the pages, and the Solo
            s = ThreadingHTTPServer(("127.0.0.1", port), Solo)
            s.daemon_threads = True
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.srv.append(s)

    def tearDown(self):
        for s in self.srv:
            s.shutdown()
            s.server_close()
        self.assertIsNone(self.p.poll(), "web_front died")

    def cpu(self):
        with open("/proc/%d/stat" % self.p.pid) as s:
            f = s.read().rsplit(")", 1)[1].split()
        return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")

    def test_page_and_headers_pass_unchanged(self):
        s, h, b = get("/api/status?t=1", {"X-Auth-Token": "tok", "Cookie": "solo_session=q", "Host": "10.1.1.1"})
        self.assertEqual((s, b), (200, b"page /api/status?t=1"))
        self.assertEqual(h["Set-Cookie"], "solo_session=abc; HttpOnly")
        sent = Solo.seen[0][1]
        self.assertEqual((sent["X-Auth-Token"], sent["Cookie"], sent["Host"]), ("tok", "solo_session=q", "10.1.1.1"))

    def test_refusal_passes(self):
        self.assertEqual(get("/gone")[0], 401)

    def test_big_file(self):
        self.assertEqual(get("/big")[2], BIG)

    def test_big_upload(self):
        self.assertEqual(get("/up", method="POST", body=BIG)[2].decode(), hashlib.md5(BIG).hexdigest())

    def test_head_in_pieces(self):
        s = socket.create_connection(("127.0.0.1", PORT))
        for part in (b"GET /pie", b"ces HTTP/1.1\r\nHo", b"st: a\r\n\r", b"\n"):
            s.sendall(part)
            time.sleep(0.05)
        self.assertIn(b"page /pieces", s.makefile("rb").read())
        s.close()

    def test_huge_head_passes(self):
        self.assertEqual(get("/x", {"X-A": "a" * 20000})[0], 200)

    def test_browser_that_closes_its_sending_side(self):
        s = socket.create_connection(("127.0.0.1", PORT))
        s.sendall(b"GET /slow HTTP/1.0\r\n\r\n")
        s.shutdown(socket.SHUT_WR)
        c0 = self.cpu()
        self.assertTrue(s.makefile("rb").read().endswith(b"late"))
        self.assertLess(self.cpu() - c0, 0.3, "busy loop")
        s.close()

    def test_stream_ends_when_the_viewer_leaves(self):
        n = Solo.streams_ended
        s = socket.create_connection(("127.0.0.1", PORT))
        s.sendall(b"GET /stream HTTP/1.1\r\n\r\n")
        self.assertTrue(s.recv(5000))
        s.close()
        time.sleep(1)
        self.assertEqual(Solo.streams_ended, n + 1)

    def test_many_at_once(self):
        out = []
        ts = [threading.Thread(target=lambda: out.append(get("/big")[2] == BIG)) for _ in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out, [True] * 20)

    def test_too_many_silent_ones_dont_stop_it(self):
        ss = [socket.create_connection(("127.0.0.1", PORT)) for _ in range(60)]
        time.sleep(0.3)
        [s.close() for s in ss]
        time.sleep(0.7)
        self.assertEqual(get("/a")[0], 200)

    def test_who_answers(self):
        def service(port, name):
            class Here(Solo):
                def do_GET(self):
                    self.answer(name + b" " + self.path.encode())

                def do_POST(self):
                    self.answer(name + b" " + self.rfile.read(int(self.headers["Content-Length"])))
            s = ThreadingHTTPServer(("127.0.0.1", port), Here)
            threading.Thread(target=s.serve_forever, daemon=True).start()
            return s
        for s in self.srv:                  # all four different here
            s.shutdown()
            s.server_close()
        where = {b"params": PARAMS, b"cockpit": COCKPIT, b"site": SITE, b"solo": SOLO}
        self.srv = [service(p, n) for n, p in where.items()]
        for name, paths in {
                b"params": "/api/params /api/params?q=RTL&token=x /api/params/presets /api/params/save /api/parameters/fetch-status "
                           "/api/params/reset-defaults /api/params/reset-defaults/status /api/calib/status /api/calib/imu/start",
                b"cockpit": "/api/telemetry?msgs_since=4 /api/precland/check /api/camera/check /api/action /api/precland/target "
                            "/api/precland/note /api/follow/location /api/rtk/rtcm /api/calib/gps",
                b"solo": "/api/flash/status /api/flash/start /api/firmware/check /api/gimbal/status /api/golden/start /api/busy "
                         "/api/logviewer/flightlogs /api/logs/download /api/wifi/status /api/pair/start",
                b"site": "/ /app.js /api/status /api/auth/login /api/auth/check /api/version /api/paramsx /api/actions /api/busyx "
                         "/api/controller/config /api/site/login /params /log-viewer/api.js /api/cube/busy"}.items():
            for p in paths.split():
                self.assertEqual(get(p)[2], name + b" " + p.encode())
                self.assertEqual(get(p, method="POST", body=b"{1}")[2], name + b" {1}", p)

    def test_a_service_that_is_not_running(self):
        for p in ("/api/params", "/api/telemetry"):
            with self.assertRaises((ConnectionError, http.client.HTTPException)):
                get(p)

    def test_controller_settings(self):
        s, h, _ = get("/controller", HTML)
        self.assertEqual((s, h["Location"]), (302, "http://127.0.0.1:8080/"))
        self.assertEqual(get("/controllers", HTML)[0], 200)

    def test_openipc_mode_goes_to_the_settings(self):
        open(self.mode, "w").close()
        try:
            self.assertEqual(get("/", HTML)[0], 302)
        finally:
            os.remove(self.mode)
        self.assertEqual(get("/", HTML)[0], 200)

    def test_site_away_page(self):
        s, h, b = get("/", HTML)
        self.assertEqual(s, 503)
        self.assertIn(b"still starting", b)
        self.assertEqual(len(b), int(h["Content-Length"]))

    def test_solo_away_requests_are_cut_off(self):
        for a in (dict(path="/api/status"), dict(path="/api/logs/download", headers=HTML), dict(path="/app.js"),
                  dict(path="/api/flash/upload-apj", method="POST", body=b"z" * 100000)):
            with self.assertRaises((ConnectionError, http.client.HTTPException)):
                get(**a)

    def test_solo_away_host_silent(self):
        # a listener that never accepts, its queue full: connect() hangs as with a Solo out of range
        l = socket.socket()
        l.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        l.bind(("127.0.0.1", SOLO))
        l.listen(0)
        fill = []
        for _ in range(4):
            s = socket.socket()
            s.setblocking(False)
            s.connect_ex(("127.0.0.1", SOLO))
            fill.append(s)
        t = time.time()
        with self.assertRaises((ConnectionError, http.client.HTTPException)):
            get("/api/flash/status")
        self.assertTrue(2.5 < time.time() - t < 5)
        [s.close() for s in fill + [l]]

    def test_idle_costs_nothing(self):
        c0 = self.cpu()
        time.sleep(2)
        self.assertLess(self.cpu() - c0, 0.05)


if __name__ == "__main__":
    unittest.main()
