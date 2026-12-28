#!/usr/bin/env python3
# Tests for cockpit_video (PC, Linux, as root: it uses a packet socket on lo; needs ffmpeg).
#   sudo python3 test_cockpit_video.py ./cockpit_video
# Best in a network namespace of its own: unshare -rn sh -c 'ip link set lo up; make test'
# A made-up Solo sends RTP H.264 to 127.0.0.1:5550, where this script is also the stock
# app_streamer: it must keep getting every packet while cockpit_video looks on.
import json
import random
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings

BIN = sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "./cockpit_video"
HTTP, VID = 18090, 5550
SC = b"\0\0\0\1"


def clip(extra, secs=4, kbps=3000):
    """Annex-B H.264, 720p24 without B frames, as NAL units grouped per picture."""
    with tempfile.NamedTemporaryFile(suffix=".h264") as f:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24", "-t", str(secs),
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                        "-b:v", "%dk" % kbps, "-x264-params", extra, "-f", "h264", f.name], check=True)
        return nals(f.read())


def nals(b):
    return [x for x in (p.rstrip(b"\0") for p in b.split(SC[1:])[1:]) if x and x[0] & 31 != 6]


def pictures(ns):
    out, has_slice = [[]], False
    for n in ns:
        sl = n[0] & 31 in (1, 5)
        if has_slice and (not sl or n[1] & 0x80):          # first_mb_in_slice 0: a new picture
            out.append([])
            has_slice = False
        out[-1].append(n)
        has_slice |= sl
    return out


class Solo:
    """Sends RTP to the video port; drop = chance to lose a packet."""
    def __init__(self, ssrc=1, seq=65500):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.ssrc, self.seq, self.ts, self.sent = ssrc, seq, 0, 0
        self.lost = 0

    def pkt(self, pl, mark=0, drop=0.0, twice=False):
        h = struct.pack(">BBHII", 0x80, 96 | mark << 7, self.seq & 0xffff, self.ts, self.ssrc)
        self.seq += 1
        if random.random() < drop:
            self.lost += 1
            return False
        for _ in range(1 + twice):
            self.s.sendto(h + pl, ("127.0.0.1", VID))
            self.sent += 1
        return True

    def picture(self, ns, drop=0.0, twice=False):
        """Returns the NAL units that got through whole."""
        good, small = [], [n for n in ns if n[0] & 31 in (7, 8)]
        if len(small) > 1:                      # SPS + PPS in one STAP-A
            if self.pkt(bytes([24]) + b"".join(struct.pack(">H", len(n)) + n for n in small), 0, drop, twice):
                good += small
            ns = [n for n in ns if n not in small]
        for n in ns:
            if len(n) < 1400:
                ok = self.pkt(n, 1, drop, twice)
            else:
                ok, parts = True, [n[1:][i:i + 1398] for i in range(0, len(n) - 1, 1398)]
                for i, p in enumerate(parts):
                    fu = (i == 0) << 7 | (i == len(parts) - 1) << 6 | n[0] & 31
                    ok &= self.pkt(bytes([n[0] & 0xe0 | 28, fu]) + p, i == len(parts) - 1, drop, twice)
            if ok:
                good.append(n)
        self.ts += 3750
        return good


def get(path, method="GET", headers=""):
    s = socket.create_connection(("127.0.0.1", HTTP), 5)
    s.sendall(("%s %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n%s\r\n" % (method, path, HTTP, headers)).encode())
    b = b""
    while True:
        d = s.recv(65536)
        if not d:
            s.close()
            return b.split(b"\r\n\r\n", 1)
        b += d


def status():
    return json.loads(get("/api/video/status")[1])


class Viewer(threading.Thread):
    def __init__(self, rcvbuf=0):
        super().__init__(daemon=True)
        self.s = socket.socket()
        if rcvbuf:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.s.connect(("127.0.0.1", HTTP))
        self.s.sendall(b"GET /api/video/h264 HTTP/1.1\r\nHost: x\r\n\r\n")
        self.data, self.go, self.ended = b"", threading.Event(), False
        self.go.set()
        self.start()

    def run(self):
        try:
            while True:
                self.go.wait()
                d = self.s.recv(65536)
                if not d:
                    break
                self.data += d
        except OSError:
            pass
        self.ended = True

    def got(self):
        return nals(self.data.split(b"\r\n\r\n", 1)[1]) if b"\r\n\r\n" in self.data else []


def same(n):                    # the NAL header may be relabelled to IDR
    return bytes([n[0] & 0xe0]) + n[1:]


class T(unittest.TestCase):
    def assertEqual(self, a, b, msg=None):              # don't print megabytes of video
        if isinstance(a, list) and a and isinstance(a[0], bytes) and a != b:
            k = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            self.fail("%d units, not %d; first difference at %d; types %s not %s" % (
                len(a), len(b), k, [n[0] & 31 for n in a[k:k + 12]], [n[0] & 31 for n in b[k:k + 12]]))
        super().assertEqual(a, b, msg)

    @classmethod
    def setUpClass(cls):
        cls.idr = clip("keyint=24:scenecut=0:repeat-headers=1:sliced-threads=0:slices=1")
        cls.slices = clip("keyint=24:scenecut=0:repeat-headers=1:slices=4:sliced-threads=0")
        cls.big = clip("keyint=24:scenecut=0:repeat-headers=1:sliced-threads=0:slices=1", 4, 12000)

    def setUp(self):
        random.seed(7)
        self.streamer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)   # the stock app_streamer
        self.streamer.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
        self.streamer.bind(("127.0.0.1", VID))
        self.p = subprocess.Popen([BIN, "--listen", "127.0.0.1", "--http", str(HTTP)] + self.auth_args(), stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", HTTP), 1).close()
                break
            except OSError:
                time.sleep(0.1)

    def auth_args(self):
        return ["--no-auth"]

    def tearDown(self):
        self.p.terminate()
        out = self.p.communicate(timeout=10)[0].decode()
        self.streamer.close()
        self.assertEqual(self.p.returncode, 0, out)         # also: no address / undefined sanitizer report
        self.assertNotIn("runtime error", out)

    def streamed(self):
        self.streamer.setblocking(False)
        n = 0
        try:
            while True:
                self.streamer.recv(65536)
                n += 1
        except BlockingIOError:
            return n

    def play(self, solo, pics, fps=240.0, **kw):
        good = []
        for pic in pics:
            good += solo.picture(pic, **kw)
            time.sleep(1 / fps)
        return good

    def viewer(self, **kw):
        v = Viewer(**kw)
        for _ in range(50):
            if status()["handshake_connected"]:
                return v
            time.sleep(0.05)
        self.fail("no tap")

    def test_whole_stream_and_stock_unharmed(self):
        v, solo = self.viewer(), Solo()
        good = self.play(solo, pictures(self.idr))
        time.sleep(0.3)
        self.assertEqual(v.got(), good)                     # byte for byte, SPS / PPS before each keyframe
        s = status()
        self.assertEqual((s["lost_packets"], s["viewer_skips"], s["packet_count"]), (0, 0, solo.sent))
        self.assertEqual(s["keyframe_interval_frames"], 24)
        self.assertEqual(self.streamed(), solo.sent)        # app_streamer got everything

    def test_nothing_read_without_viewer(self):
        self.play(Solo(), pictures(self.idr)[:20])
        s = status()
        self.assertEqual((s["packet_count"], s["handshake_connected"]), (0, False))

    def test_loss_drops_only_broken_units(self):
        v, solo = self.viewer(), Solo()
        pics = pictures(self.idr)
        good = self.play(solo, pics[:1]) + self.play(solo, pics[1:], drop=0.02)
        time.sleep(0.3)
        got = [n for n in v.got() if n[0] & 31 in (1, 5)]
        self.assertGreater(solo.lost, 5)
        self.assertEqual(got, [n for n in good if n[0] & 31 in (1, 5)])
        self.assertLessEqual(status()["lost_packets"], solo.lost)
        self.assertGreater(status()["dropped_nals"], 0)

    def test_doubles_and_encoder_restart(self):
        v, pics = self.viewer(), pictures(self.idr)
        good = self.play(Solo(), pics[:24], twice=True)
        good += self.play(Solo(ssrc=2, seq=100), pics[24:48])
        good += self.play(Solo(ssrc=2, seq=30000), pics[48:72])    # same SSRC, jumped
        time.sleep(0.3)
        self.assertEqual(v.got(), good)
        self.assertEqual(status()["stream_restarts"], 2)

    def test_slices_count_as_one_picture(self):
        v, pics = self.viewer(), pictures(self.slices)
        good = self.play(Solo(), pics, fps=600)
        time.sleep(0.3)
        self.assertEqual(v.got(), good)
        self.assertEqual(status()["keyframe_interval_frames"], 24)

    def test_second_viewer_starts_at_once(self):
        v, solo, pics = self.viewer(), Solo(), pictures(self.idr)
        self.play(solo, pics[:36])
        w = Viewer()
        time.sleep(0.2)
        want = [n for p in pics[24:36] for n in p]
        self.assertEqual(w.got(), want)                     # from the last keyframe, before any new packet
        self.play(solo, pics[36:60])
        time.sleep(0.3)
        self.assertEqual(w.got(), [n for p in pics[24:60] for n in p])
        self.assertTrue(v.got())

    def test_no_keyframe_starts_relabelled(self):
        v, pics = self.viewer(), pictures(self.idr)
        solo = Solo()
        only_p = [p for p in pics if len(p) == 1]
        solo.picture(pics[0][:-1])                          # SPS / PPS, then no keyframe
        self.play(solo, only_p[:40], fps=24)
        time.sleep(0.2)
        got = v.got()
        self.assertEqual([n[0] & 31 for n in got[:4]], [7, 8, 5, 1])
        self.assertIn(same(got[2]), [same(n) for p in only_p for n in p])
        self.assertEqual(status()["viewer_fallback_starts"], 1)

    def test_only_the_first_i_slice_is_relabelled(self):
        """The Solo's keyframes are I slices, not IDR. Relabelling them all gave a black picture."""
        ns = clip("keyint=240:min-keyint=240:scenecut=0:repeat-headers=1:sliced-threads=0:slices=1:ipratio=1.4", 4)
        pics = pictures(ns)
        # an I slice of type 1: first_mb 0, slice type 7 (I), then anything
        isl = b"\x61\x88\x84" + b"\x55" * 3000
        head = pics[0][:2]
        seq = [head + [isl]] + pics[1:20] + [head + [isl[:-1] + b"\x66"]] + pics[20:40] \
            + [head + [isl[:-1] + b"\x77"]] + pics[40:50]
        v, solo = self.viewer(), Solo()
        self.play(solo, seq[:30])
        w = Viewer()
        time.sleep(0.2)
        self.play(solo, seq[30:])
        time.sleep(0.3)
        a = [n for n in v.got() if n[0] & 31 in (1, 5)]
        b = [n for n in w.got() if n[0] & 31 in (1, 5)]
        want = [n for p in seq for n in p if n[0] & 31 in (1, 5)]
        self.assertEqual(a, [b"\x65" + want[0][1:]] + want[1:])
        self.assertEqual(b, [b"\x65" + want[20][1:]] + want[21:])

    def test_slow_viewer_skips_and_never_gets_half_a_unit(self):
        v, slow = self.viewer(), None
        solo, pics = Solo(), pictures(self.big)
        slow = Viewer(rcvbuf=4096)
        time.sleep(0.2)
        slow.go.clear()
        good = self.play(solo, pics[:60], fps=24)
        slow.go.set()
        good += self.play(solo, pics[60:], fps=24)
        time.sleep(0.5)
        self.assertEqual(v.got(), good)                     # the other viewer doesn't notice
        self.assertGreater(status()["viewer_skips"], 0)
        known, got = set(good), slow.got()
        self.assertEqual([n for n in got if n not in known], [])
        self.assertLess(len(got), len(good))
        self.assertEqual(got[-1], good[-1])                 # and it is up to date again
        order = [good.index(n) for n in got if n[0] & 31 in (1, 5)]
        self.assertEqual(order, sorted(order))
        for a, b in zip(order, order[1:]):
            if b != a + 1 and not all(good[k][0] & 31 in (7, 8) for k in range(a + 1, b)):
                self.assertEqual(good[b][0] & 31, 5)        # picks up on a keyframe

    def test_stalled_viewer_and_no_video(self):
        v, solo = self.viewer(), Solo()
        self.play(solo, pictures(self.idr)[:10])
        time.sleep(3.2)                                     # no video: ends, so the browser reconnects
        self.assertTrue(v.ended)
        time.sleep(5)
        self.assertFalse(status()["handshake_connected"])   # tap closed again

    def test_restart_and_http(self):
        v, solo, pics = self.viewer(), Solo(), pictures(self.idr)
        self.play(solo, pics[:30])
        head, body = get("/api/video/restart", "POST", "Content-Length: 0\r\n")
        self.assertTrue(json.loads(body)["success"])
        self.play(solo, pics[30:60])
        time.sleep(0.3)
        self.assertEqual(v.got(), [n for p in pics[:30] + pics[48:60] for n in p])
        self.assertIn(b"404", get("/etc/passwd")[0])
        own = get("/api/video/status", headers="Origin: http://127.0.0.1\r\n")[0]
        other = get("/api/video/status", headers="Origin: http://example.org\r\n")[0]
        trick = get("/api/video/status", headers="Origin: http://127.0.0.1.example.org\r\n")[0]
        self.assertIn(b"Access-Control-Allow-Origin: http://127.0.0.1\r\n", own)
        self.assertNotIn(b"Access-Control-Allow-Origin", other + trick)

    def test_junk(self):
        v, s = self.viewer(), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for _ in range(20000):
            b = bytearray(random.randbytes(random.randrange(0, 80)))
            if b and random.random() < 0.9:
                b[0] = 0x80 | b[0] & 0x3f
                if len(b) > 12 and random.random() < 0.7:
                    b[0] = 0x80
                    b[12] = random.choice((24, 28, 1, 5, 7, 8, 0x7c))
            s.sendto(b, ("127.0.0.1", VID))
        for req in (b"\r\n\r\n", b"GET\r\n\r\n", b"x" * 5000, b"GET " + b"/" * 300 + b" HTTP/1.1\r\n\r\n"):
            c = socket.create_connection(("127.0.0.1", HTTP), 5)
            c.sendall(req)
            c.close()
        extra = [socket.create_connection(("127.0.0.1", HTTP), 5) for _ in range(12)]
        time.sleep(0.3)
        for c in extra:
            c.close()
        time.sleep(0.2)
        self.assertGreater(status()["packet_count"], 1000)
        v.s.close()

    def test_password(self):
        """Every answer needs a login that the Solo (a pretend one here) confirms."""
        self.tearDown()
        import http.server
        asked, mode = [], ["ok"]

        class Utility(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, self.headers.get("X-Auth-Token")))
                if mode[0] == "hang":
                    time.sleep(4)
                    return
                ok = self.headers.get("X-Auth-Token") == "a" * 48
                b = json.dumps({"authenticated": ok, "default_password": True if ok else None}).encode()
                self.send_response(500 if mode[0] == "error" else 200)
                self.end_headers()
                self.wfile.write(b[:8])                     # in two pieces
                self.wfile.flush()
                time.sleep(0.05)
                self.wfile.write(b[8:])

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 18091), Utility)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.auth_args = lambda: ["--auth", "127.0.0.1:18091"]
        self.setUp()
        good = "X-Auth-Token: %s\r\n" % ("a" * 48)
        for path, method in (("status", "GET"), ("h264", "GET"), ("restart", "POST")):
            for h in ("", "X-Auth-Token: \r\n", "X-Auth-Token: %s\r\n" % ("b" * 48), "X-Auth-Token: a b\r\n",
                      "X-Auth-Token: %s\r\n" % ("a" * 300), "Cookie: solo_session=%s\r\n" % ("a" * 48)):
                head, body = get("/api/video/" + path, method, h)
                self.assertIn(b" 401 ", head.split(b"\r\n")[0], (path, h))
                self.assertNotIn(b"packet_count", body)
        self.assertEqual({a[1] for a in asked}, {"b" * 48})     # nonsense isn't even sent on
        self.assertIn(b" 200 ", get("/api/video/status", headers=good)[0])
        self.assertIn(b" 200 ", get("/api/video/status", headers="Authorization: Bearer %s\r\n" % ("a" * 48))[0])
        self.assertIn(b" 200 ", get("/api/video/restart", "POST", good)[0])
        self.assertEqual({a[0] for a in asked}, {"/api/auth/check"})

        v = socket.create_connection(("127.0.0.1", HTTP), 5)
        v.sendall(b"GET /api/video/h264 HTTP/1.1\r\nHost: x\r\n" + good.encode() + b"\r\n")
        time.sleep(0.5)
        solo, pics = Solo(), pictures(self.idr)[:24]
        self.play(solo, pics)
        time.sleep(0.2)
        self.assertEqual(nals(v.recv(8 << 20).split(b"\r\n\r\n", 1)[1])[0], pics[0][0])
        mode[0] = "hang"                                    # the Solo doesn't answer: no, and the video goes on
        t = time.time()
        res = []
        th = threading.Thread(target=lambda: res.append(get("/api/video/status", headers=good)))
        th.start()
        for p in pictures(self.idr)[24:90]:
            solo.picture(p)
            time.sleep(1 / 20)
            v.recv(1 << 20)
        th.join()
        self.assertIn(b" 503 ", res[0][0])
        self.assertTrue(2.5 < time.time() - t < 5)
        mode[0] = "error"
        self.assertIn(b" 503 ", get("/api/video/status", headers=good)[0])
        srv.shutdown()
        srv.server_close()
        self.assertIn(b" 503 ", get("/api/video/status", headers=good)[0])
        v.close()

    def test_stick_timing(self):
        p = subprocess.Popen([BIN, "--sticks", "3"], stdout=subprocess.PIPE)
        time.sleep(0.5)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for i in range(100):
            s.sendto(b"rc", ("127.0.0.1", 5005))
            time.sleep(0.12 if i == 50 else 0.02)
        out = p.communicate(timeout=10)[0].decode()
        m = re.search(r"sticks: (\d+) packets, .*median ([\d.]+) ms, .*longest ([\d.]+) ms", out)
        self.assertTrue(m, out)
        self.assertEqual(int(m.group(1)), 100)
        self.assertTrue(19 < float(m.group(2)) < 25 and 119 < float(m.group(3)) < 150, out)


if __name__ == "__main__":
    warnings.simplefilter("ignore", ResourceWarning)
    unittest.main(verbosity=2, warnings="ignore")
