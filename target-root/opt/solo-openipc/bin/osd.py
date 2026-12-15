#!/usr/bin/env python
# /opt/solo-openipc/bin/osd.py  (stock Python 2.7 only on the controller)
#
# Classic HDMI flight OSD (OSD_STYLE=classic; the default is bin/hdmi_osd) drawn on the i.MX6 background framebuffer (fb0, "DISP3 BG",
# RGB565) while the video plays on the foreground plane (fb1 / V4L2 output,
# fed by mfw_v4lsink). The IPU display processor combines the two planes in
# hardware with a colour key: fb0 is made opaque (MXCFB_SET_GBL_ALPHA 255) and
# every pure-black fb0 pixel (MXCFB_SET_CLR_KEY 0x000000) shows the video.
# The text is white/coloured with a near-black outline, so it never uses the
# key colour. This kernel refuses per-pixel alpha (MXCFB_SET_LOC_ALPHA) on fb0,
# so the translucent boxes behind the text are an ordered dither: a 4x4 Bayer
# pattern of box-coloured and key (video) pixels, OSD_BG_OPACITY in 1/16 steps.
# The VPU decode path is untouched; the CPU only redraws a text area when its
# text changes, from cached pre-composited glyph rows.
#
# While no video is being decoded (VPU_CODEC_IRQ count in /proc/interrupts
# not moving) the colour key is off and the splash is shown with the OSD on top.
#
# Inputs:
#   - MAVLink (v1/v2) on UDP 127.0.0.1:OSD_PORT: rc_bridge.py copies the WFB
#     telemetry downlink there. HEARTBEAT, SYS_STATUS, GPS_RAW_INT,
#     GLOBAL_POSITION_INT, VFR_HUD, HOME_POSITION and STATUSTEXT are used.
#   - Video link quality: the last PKT / RX_ANT lines of wfb_rx-video.log.
#
# Look (etc/openipc.conf, re-read when the file changes, no restart needed):
#   OSD_TEXT_SIZE   s | m | l            (16x28, 20x36, 24x45 px cells)
#   OSD_BG          none | dark | grey | blue   box colour behind the text
#   OSD_BG_OPACITY  0..100               % of box pixels (dithered over the video)
#   OSD_UNITS       metric | imperial    default for the two below
#   OSD_DIST_UNIT   m | ft               altitude, home distance, climb rate
#   OSD_SPEED_UNIT  ms | kmh | mph | kn  ground speed (metric default m/s, as hdmi_osd)
#   OSD_BATT_TYPE   auto | lipo | liion  battery %: flight controller's (auto), or from the
#                                        voltage with the LiPo / Li-ion curve (as hdmi_osd)
#   OSD_BATT_CELLS  0..14                cells in series, 0 = from the voltage
#
#   osd.py            run (start-video.sh starts it when OSD=1)
#   osd.py --demo     draw changing sample values, no MAVLink needed
#
# The drawing code also runs under Python 3, so scripts/host/osd-preview.py can
# render the OSD to a PNG on the PC.

import base64
import fcntl
import gzip
import math
import mmap
import os
import signal
import socket
import struct
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

CONF = "/opt/solo-openipc/etc/openipc.conf"
DEFAULTS = {"OSD_PORT": "14650", "TARGET_SYSID": "1", "LOG_DIR": "/log/solo-openipc",
            "SPLASH": "/opt/solo-openipc/share/solo-ng.fb.gz", "OSD_MARGIN": "40",
            "OSD_UNITS": "metric", "OSD_DIST_UNIT": "", "OSD_SPEED_UNIT": "",
            "OSD_BATT_TYPE": "auto", "OSD_BATT_CELLS": "0",
            "OSD_TEXT_SIZE": "m", "OSD_BG": "dark",
            "OSD_BG_OPACITY": "50"}

# linux/fb.h
FBIOGET_VSCREENINFO = 0x4600
FBIOGET_FSCREENINFO = 0x4602
# linux/mxcfb.h (Freescale BSP)
MXCFB_SET_GBL_ALPHA = 0x40084621   # _IOW('F', 0x21, struct mxcfb_gbl_alpha {int enable, alpha})
MXCFB_SET_CLR_KEY = 0x40084622     # _IOW('F', 0x22, struct mxcfb_color_key {int enable, u32 key})
KEYPX = b"\0\0"                    # RGB565 black = "show the video here"
OUTLINE = (8, 4, 8)                # near-black outline (RGB565 0x0821), never the key

COPTER_MODES = {0: "STABILIZE", 1: "ACRO", 2: "ALT HOLD", 3: "AUTO", 4: "GUIDED", 5: "LOITER",
                6: "RTL", 7: "CIRCLE", 9: "LAND", 11: "DRIFT", 13: "SPORT", 14: "FLIP",
                15: "AUTOTUNE", 16: "POSHOLD", 17: "BRAKE", 18: "THROW", 19: "AVOID ADSB",
                20: "GUIDED NOGPS", 21: "SMART RTL", 22: "FLOWHOLD", 23: "FOLLOW",
                24: "ZIGZAG", 25: "SYSTEMID", 26: "AUTOROTATE", 27: "AUTO RTL"}
COPTER_TYPES = (2, 3, 4, 13, 14, 15)   # MAV_TYPE quad, coax, heli, hexa, octo, tri

# Palette
WHITE = (245, 245, 245)
DIM = (165, 178, 190)       # units and labels
ACCENT = (95, 200, 255)     # icons
GREEN = (95, 225, 125)
AMBER = (255, 190, 50)
RED = (255, 85, 80)
PILL_RED = (205, 38, 38)
PILL_GREEN = (28, 135, 72)
PILL_AMBER = (190, 120, 0)
BOX_COLOURS = {"dark": (18, 20, 26), "grey": (62, 66, 74), "blue": (16, 34, 70)}

# Icon glyphs (scripts/host/make-osd-font.py ICONS, from chr(128))
I_BATT, I_GPS, I_HOME, I_SIGNAL, I_UP, I_DOWN, I_TEMP, I_ALT, I_SPEED = [chr(128 + i) for i in range(9)]
DEG = chr(127)

# 4x4 ordered-dither thresholds
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def load_conf(path=CONF):
    cfg = dict(DEFAULTS)
    try:
        for line in open(path):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if v[:1] in ('"', "'"):
                e = v.find(v[0], 1)
                v = v[1:e] if e > 0 else v[1:]
            else:
                v = v.split("#", 1)[0].strip()
            cfg[k.strip()] = v
    except IOError:
        pass
    return cfg


def rgb565(c):
    r, g, b = c
    return struct.pack("<H", ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))


# ------------------------------------------------------------------ battery

# Per-cell resting voltage for 0, 5, ... 100 % (the same tables as hdmi_osd).
VT_LIPO = (3.30, 3.61, 3.69, 3.71, 3.73, 3.75, 3.77, 3.79, 3.80, 3.82, 3.84,
           3.85, 3.87, 3.91, 3.95, 3.98, 4.02, 4.08, 4.11, 4.15, 4.20)
VT_LIION = (3.00, 3.10, 3.20, 3.27, 3.33, 3.39, 3.44, 3.49, 3.54, 3.58, 3.62,
            3.67, 3.72, 3.77, 3.82, 3.87, 3.93, 3.99, 4.05, 4.12, 4.20)


def volt_pct(volt, cells, liion):
    """Battery % from the pack voltage, or None when there is none."""
    if volt is None or volt < 2.5 or cells < 1:
        return None
    vt = VT_LIION if liion else VT_LIPO
    vc = volt / cells
    if vc <= vt[0]:
        return 0
    for i in range(1, len(vt)):
        if vc <= vt[i]:
            return (i - 1) * 5 + int((vc - vt[i - 1]) / (vt[i] - vt[i - 1]) * 5 + 0.5)
    return 100


# ------------------------------------------------------------------ style

class Style(object):
    """The look and units from openipc.conf, with every value checked."""

    def __init__(self, cfg):
        def pick(key, allowed, dflt):
            v = (cfg.get(key) or "").lower()
            return v if v in allowed else dflt
        imperial = (cfg.get("OSD_UNITS") or "").lower() == "imperial"
        self.dist_u = pick("OSD_DIST_UNIT", ("m", "ft"), "ft" if imperial else "m")
        self.speed_u = pick("OSD_SPEED_UNIT", ("kmh", "ms", "mph", "kn"), "mph" if imperial else "ms")
        self.size = pick("OSD_TEXT_SIZE", ("s", "m", "l"), "m")
        self.batt_type = pick("OSD_BATT_TYPE", ("auto", "lipo", "liion"), "auto")
        try:
            self.batt_cells = int(cfg.get("OSD_BATT_CELLS") or 0)
        except ValueError:
            self.batt_cells = 0
        if not 0 <= self.batt_cells <= 14:
            self.batt_cells = 0
        bg = pick("OSD_BG", ("none", "dark", "grey", "blue"), "dark")
        try:
            op = max(0, min(100, int(cfg.get("OSD_BG_OPACITY") or 0)))
        except ValueError:
            op = 50
        self.level = 0 if bg == "none" else int(round(op * 16 / 100.0))
        self.boxpx = rgb565(BOX_COLOURS.get(bg, BOX_COLOURS["dark"]))
        try:
            self.margin = max(0, min(200, int(cfg.get("OSD_MARGIN") or 40)))
        except ValueError:
            self.margin = 40

    # Number and unit as separate spans, so the unit can be drawn dimmer.
    def dist(self, m):
        if self.dist_u == "ft":
            ft = m * 3.28084
            return ("%d" % ft, "ft") if abs(ft) < 10000 else ("%.1f" % (m / 1609.34), "mi")
        return ("%d" % m, "m") if abs(m) < 10000 else ("%.1f" % (m / 1000.0), "km")

    def climb(self, ms):
        if self.dist_u == "ft":
            return "%.1f" % abs(ms * 3.28084), "ft/s"
        return "%.1f" % abs(ms), "m/s"

    def gspeed(self, ms):
        if self.speed_u == "ms":
            return "%.1f" % ms, "m/s"
        f, u = {"kmh": (3.6, "km/h"), "mph": (2.23694, "mph"), "kn": (1.94384, "kn")}[self.speed_u]
        return "%d" % (ms * f), u


# ------------------------------------------------------------------ framebuffer

class Framebuffer(object):
    """fb0 stays 16-bit RGB565; black (key) pixels show the video."""

    def __init__(self, splash_path, dev="/dev/fb0"):
        self.fd = os.open(dev, os.O_RDWR)
        v = struct.unpack("<40I", fcntl.ioctl(self.fd, FBIOGET_VSCREENINFO, "\0" * 160))
        self.w, self.h, bpp = v[0], v[1], v[6]
        if bpp != 16:
            raise RuntimeError("fb0 is %d bpp, expected 16" % bpp)
        fix = fcntl.ioctl(self.fd, FBIOGET_FSCREENINFO, "\0" * 68)
        self.stride = struct.unpack_from("<I", fix, 44)[0]
        self.mm = mmap.mmap(self.fd, self.stride * self.h, mmap.MAP_SHARED,
                            mmap.PROT_READ | mmap.PROT_WRITE)
        self.splash = load_splash(splash_path, self.w, self.h)
        self.video = None
        log("fb0 %dx%d stride %d, RGB565, colour key black" % (self.w, self.h, self.stride))

    def bg_row(self, x, y, n):
        """n pixels of background at (x, y): the splash, or the key colour under video."""
        if self.video or self.splash is None:
            return KEYPX * n
        o = (y * self.w + x) * 2
        return self.splash[o:o + 2 * n]

    def set_video(self, on, force=False):
        """on: fb0 opaque except black, which shows the video plane. off: plain fb0 with the splash."""
        if on == self.video and not force:
            return False
        self.video = on
        for y in range(self.h):
            self.mm[y * self.stride:y * self.stride + self.w * 2] = self.bg_row(0, y, self.w)
        self.blend()
        return True

    def blend(self):
        if self.video:
            fcntl.ioctl(self.fd, MXCFB_SET_GBL_ALPHA, struct.pack("<ii", 1, 255))
            fcntl.ioctl(self.fd, MXCFB_SET_CLR_KEY, struct.pack("<iI", 1, 0x000000))
        else:
            fcntl.ioctl(self.fd, MXCFB_SET_CLR_KEY, struct.pack("<iI", 0, 0))
            fcntl.ioctl(self.fd, MXCFB_SET_GBL_ALPHA, struct.pack("<ii", 1, 0))

    def blit_rows(self, x, y, rows):
        off = y * self.stride + x * 2
        for r in rows:
            self.mm[off:off + len(r)] = r
            off += self.stride

    def restore(self):
        """Back to how start-video.sh left it: no colour key, video over fb0, splash."""
        try:
            fcntl.ioctl(self.fd, MXCFB_SET_CLR_KEY, struct.pack("<iI", 0, 0))
            fcntl.ioctl(self.fd, MXCFB_SET_GBL_ALPHA, struct.pack("<ii", 1, 0))
        except IOError:
            pass
        if self.splash is not None:
            for y in range(self.h):
                o = y * self.w * 2
                self.mm[y * self.stride:y * self.stride + self.w * 2] = self.splash[o:o + self.w * 2]
        self.mm.close()
        os.close(self.fd)


def load_splash(path, w, h):
    try:
        raw = gzip.open(path).read()
        if len(raw) >= w * h * 2:
            return raw
    except (IOError, OSError):
        pass
    return None


def vpu_irqs():
    """Decoded-frame counter: VPU_CODEC_IRQ in /proc/interrupts."""
    try:
        for line in open("/proc/interrupts"):
            if "VPU_CODEC_IRQ" in line:
                return int(line.split()[1])
    except (IOError, ValueError, IndexError):
        pass
    return 0


# ------------------------------------------------------------------ text

class Font(object):
    def __init__(self, size="m"):
        mod = __import__("osd_font_" + size)
        raw = zlib.decompress(base64.b64decode("".join(mod.DATA)))
        self.w, self.h = mod.W, mod.H
        self.count = mod.COUNT
        n = self.w * self.h
        self.fill = [bytearray(raw[i * n:(i + 1) * n]) for i in range(mod.COUNT)]
        off = mod.COUNT * n
        self.outl = [bytearray(raw[off + i * n:off + (i + 1) * n]) for i in range(mod.COUNT)]
        self.cache = {}

    def glyph(self, ch, color):
        """List of rows; each row a list of 2-byte RGB565 pixels or None (transparent)."""
        key = (ch, color)
        g = self.cache.get(key)
        if g is not None:
            return g
        c = ord(ch)
        if c == 0xb0:
            c = 127
        i = c - 32
        if i < 0 or i >= self.count:
            i = ord("?") - 32
        fill, outl = self.fill[i], self.outl[i]
        cr, cg, cb = color
        orr, og, ob = OUTLINE
        px_cache = {}
        rows = []
        for y in range(self.h):
            row = []
            for x in range(self.w):
                k = y * self.w + x
                f = fill[k]
                if outl[k] < 96 and f < 96:
                    row.append(None)
                    continue
                p = px_cache.get(f)
                if p is None:
                    p = rgb565((orr + (cr - orr) * f // 255, og + (cg - og) * f // 255,
                                ob + (cb - ob) * f // 255))
                    if p == KEYPX:
                        p = rgb565(OUTLINE)
                    px_cache[f] = p
                row.append(p)
            rows.append(row)
        self.cache[key] = rows
        return rows


class Painter(object):
    """Background rows (key or splash), box rows (dithered box over that) and
    glyph cells composited onto them. Rows are cached while the video is on,
    because then the background is the same everywhere."""

    def __init__(self, fb, font, style):
        self.fb, self.font, self.style = fb, font, style
        self.cache = {}
        self.pill_px = {}

    def clear_cache(self):
        self.cache = {}

    def bg_line(self, x, y, n):
        return self.fb.bg_row(x, y, n)

    def box_line(self, x, y, n, bg):
        """n pixels at (x, y): box colour where the dither says so, else bg."""
        lvl = self.style.level
        if lvl <= 0:
            return bg
        box = self.style.boxpx
        bay = BAYER[y & 3]
        if lvl >= 16:
            return box * n
        if self.fb.video or self.fb.splash is None:
            key = ("box", x & 3, y & 3, n)
            line = self.cache.get(key)
            if line is None:
                unit = b"".join(box if bay[(x + k) & 3] < lvl else KEYPX for k in range(4))
                line = (unit * (n // 4 + 1))[:2 * n]
                self.cache[key] = line
            return line
        return b"".join(box if bay[(x + j) & 3] < lvl else bg[2 * j:2 * j + 2] for j in range(n))

    def solid(self, color, n):
        p = self.pill_px.get(color)
        if p is None:
            p = self.pill_px[color] = rgb565(color)
        return p * n

    def cell(self, ch, fg, pill, gr, x, y, under):
        """Glyph row gr of ch at absolute (x, y), over `under` (the cell's background)."""
        cw = self.font.w
        if ch == " ":
            return under if pill is None else self.solid(pill, cw)
        cacheable = pill is not None or self.fb.video or self.fb.splash is None
        if cacheable:
            key = (ch, fg, pill, gr, x & 3 if pill is None else 0, y & 3 if pill is None else 0)
            r = self.cache.get(key)
            if r is not None:
                return r
        if pill is not None:
            under = self.solid(pill, cw)
        g = self.font.glyph(ch, fg)[gr]
        r = b"".join(p if p is not None else under[2 * i:2 * i + 2] for i, p in enumerate(g))
        if cacheable:
            self.cache[key] = r
        return r


class Widget(object):
    """A fixed text area `chars` cells wide, plus a padding ring for the box.
    Redrawn only when its content changes. The box hugs the text, not the area."""

    def __init__(self, painter, x, y, chars, align="left"):
        self.p = painter
        f = painter.font
        self.padx = f.w // 2
        self.pady = max(2, f.h // 9)
        self.chars = chars
        self.align = align
        self.x, self.y = x, y                      # first text cell
        self.x0, self.y0 = x - self.padx, y - self.pady
        self.wpx = chars * f.w + 2 * self.padx
        self.hpx = f.h + 2 * self.pady
        self.last = None

    def set(self, spans, force=False):
        """spans: [(text, fg) or (text, fg, pill_colour), ...]; None clears the area."""
        if spans == self.last and not force:
            return
        self.last = spans
        p, f = self.p, self.p.font
        cw = f.w
        cells = []
        for s in spans or []:
            pill = s[2] if len(s) > 2 else None
            for ch in s[0]:
                cells.append((ch, s[1], pill))
        cells = cells[:self.chars]
        pad = self.chars - len(cells)
        if self.align == "right":
            lead = pad
        elif self.align == "center":
            lead = pad // 2
        else:
            lead = 0
        a, b = lead, lead + len(cells) - 1         # content cells
        bx0 = a * cw                               # box, in area pixels
        bx1 = (b + 1) * cw + 2 * self.padx
        rows = []
        for r in range(self.hpx):
            yy = self.y0 + r
            bg = p.bg_line(self.x0, yy, self.wpx)
            if not cells:
                rows.append(bg)
                continue
            box = p.box_line(self.x0, yy, self.wpx, bg)
            gr = r - self.pady
            if gr < 0 or gr >= f.h:
                rows.append(bg[:2 * bx0] + box[2 * bx0:2 * bx1] + bg[2 * bx1:])
                continue
            tx0 = self.padx + a * cw               # first content cell, area pixels
            parts = [bg[:2 * bx0], box[2 * bx0:2 * tx0]]
            for i, (ch, fg, pill) in enumerate(cells):
                cx = tx0 + i * cw
                parts.append(p.cell(ch, fg, pill, gr, self.x0 + cx, yy, box[2 * cx:2 * (cx + cw)]))
            te = tx0 + len(cells) * cw
            parts.append(box[2 * te:2 * bx1])
            parts.append(bg[2 * bx1:])
            rows.append(b"".join(parts))
        p.fb.blit_rows(self.x0, self.y0, rows)


# ------------------------------------------------------------------ MAVLink

class Vehicle(object):
    def __init__(self, sysid):
        self.sysid = sysid
        self.t_hb = 0.0
        self.t_any = 0.0
        self.armed = False
        self.mode = None
        self.vtype = None
        self.volt = None
        self.curr = None
        self.batt = None
        self.cells = 0       # auto cell count for the voltage-based battery %
        self.fix = None
        self.sats = None
        self.lat = self.lon = None
        self.rel_alt = None
        self.gspd = None
        self.climb = None
        self.heading = None
        self.home = None
        self.msg = None
        self.msg_t = 0.0
        self.msg_sev = 6
        self.buf = ""

    def feed(self, data):
        self.buf += data
        b = self.buf
        while True:
            i1, i2 = b.find("\xfe"), b.find("\xfd")
            idx = min([i for i in (i1, i2) if i >= 0] or [-1])
            if idx < 0:
                b = ""
                break
            b = b[idx:]
            if len(b) < 3:
                break
            plen = ord(b[1])
            if b[0] == "\xfe":
                total = 8 + plen
                if len(b) < total:
                    break
                sysid, msgid = ord(b[3]), ord(b[5])
                payload = b[6:6 + plen]
            else:
                inc = ord(b[2])
                total = 12 + plen + (13 if inc & 1 else 0)
                if len(b) < total:
                    break
                sysid = ord(b[5])
                msgid = ord(b[7]) | (ord(b[8]) << 8) | (ord(b[9]) << 16)
                payload = b[10:10 + plen]
            b = b[total:]
            if sysid == self.sysid:
                try:
                    self.handle(msgid, payload)
                except struct.error:
                    pass
        self.buf = b[-600:]

    def handle(self, msgid, p):
        now = time.time()
        if msgid == 0:   # HEARTBEAT
            p = p.ljust(9, "\0")
            custom, vtype, ap, base = struct.unpack_from("<IBBB", p)
            if vtype == 6:   # a GCS
                return
            self.t_hb = now
            self.vtype = vtype
            was = self.armed
            self.armed = bool(base & 0x80)
            if vtype in COPTER_TYPES:
                self.mode = COPTER_MODES.get(custom, "MODE %d" % custom)
            else:
                self.mode = "MODE %d" % custom
            if self.armed and not was and self.home is None and self.lat is not None:
                self.home = (self.lat, self.lon)
        elif msgid == 1:   # SYS_STATUS
            p = p.ljust(31, "\0")
            mv, ca = struct.unpack_from("<Hh", p, 14)
            rem = struct.unpack_from("<b", p, 30)[0]
            self.volt = None if mv == 0xFFFF else mv / 1000.0
            self.curr = None if ca == -1 else ca / 100.0
            self.batt = None if rem < 0 else rem
        elif msgid == 24:  # GPS_RAW_INT
            p = p.ljust(30, "\0")
            self.fix, self.sats = struct.unpack_from("<BB", p, 28)
            if self.sats == 255:
                self.sats = None
        elif msgid == 33:  # GLOBAL_POSITION_INT
            p = p.ljust(28, "\0")
            lat, lon, alt, rel = struct.unpack_from("<iiii", p, 4)
            if lat or lon:
                self.lat, self.lon = lat / 1e7, lon / 1e7
            self.rel_alt = rel / 1000.0
        elif msgid == 74:  # VFR_HUD
            p = p.ljust(20, "\0")
            air, gs, alt, climb, hdg, thr = struct.unpack_from("<ffffhH", p)
            self.gspd, self.climb, self.heading = gs, climb, hdg
        elif msgid == 242:  # HOME_POSITION
            p = p.ljust(12, "\0")
            lat, lon = struct.unpack_from("<ii", p)
            if lat or lon:
                self.home = (lat / 1e7, lon / 1e7)
        elif msgid == 253:  # STATUSTEXT
            p = p.ljust(51, "\0")
            self.msg_sev = ord(p[0])
            self.msg = p[1:51].split("\0", 1)[0]
            self.msg_t = now
        self.t_any = now

    def home_dist(self):
        if self.home is None or self.lat is None:
            return None
        la1, lo1 = map(math.radians, self.home)
        la2, lo2 = math.radians(self.lat), math.radians(self.lon)
        x = (lo2 - lo1) * math.cos((la1 + la2) / 2)
        return math.hypot(x, la2 - la1) * 6371000.0


# ------------------------------------------------------------------ video link

class LinkStats(object):
    """Reads the newest PKT / RX_ANT lines that wfb_rx -l 1000 appends every second."""

    def __init__(self, path):
        self.path = path
        self.rssi = None
        self.lost = 0
        self.fec = 0
        self.pkts = 0
        self.t = 0.0

    def poll(self):
        try:
            f = open(self.path)
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 3000))
            lines = f.read().split("\n")
            f.close()
            mtime = os.path.getmtime(self.path)
        except (IOError, OSError):
            return
        # wfb_rx writes a block's RX_ANT lines BEFORE its PKT line, same timestamp
        pkt = None
        rssi = []
        ant_ts, ants = None, []
        for line in lines:
            c = line.split("\t")
            if len(c) >= 3 and c[1] == "PKT":
                pkt = c[2].split(":")
                rssi = ants if ant_ts == c[0] else []
            elif len(c) >= 5 and c[1] == "RX_ANT":
                if ant_ts != c[0]:
                    ant_ts, ants = c[0], []
                v = c[4].split(":")
                if len(v) >= 3:
                    try:
                        ants.append(int(v[2]))
                    except ValueError:
                        pass
        if pkt and len(pkt) >= 6:
            try:
                self.pkts, self.fec, self.lost = int(pkt[0]), int(pkt[4]), int(pkt[5])
            except ValueError:
                pass
        self.rssi = max(rssi) if rssi else None
        self.t = mtime


# ------------------------------------------------------------------ layout

class Screen(object):
    """The widgets for one style; rebuilt when openipc.conf changes."""

    def __init__(self, fb, style):
        self.style = style
        font = Font(style.size)
        self.painter = Painter(fb, font, style)
        p = self.painter
        cw, ch = font.w, font.h
        pady = max(2, ch // 9)
        lh = ch + 2 * pady + max(4, ch // 6)       # row pitch: text, box padding, gap
        m = style.margin + font.w // 2             # leave room for the box padding
        cols = (fb.w - 2 * m) // cw
        top, bottom = m, fb.h - m - ch
        self.mode = Widget(p, m, top, 26)
        self.link = Widget(p, fb.w - m - 24 * cw, top, 24, "right")
        self.batt = Widget(p, m, bottom, 20)
        self.gps = Widget(p, fb.w - m - 9 * cw, bottom, 9, "right")
        between = cols - 20 - 9 - 2            # cells between battery and GPS
        if between >= 38:
            self.mid = Widget(p, m + 21 * cw, bottom, between, "center")
            msg_y = bottom - 2 * lh
        else:   # bigger text: altitude/speed row above the bottom row
            mid_chars = min(40, cols)
            self.mid = Widget(p, m + (cols - mid_chars) // 2 * cw, bottom - lh, mid_chars, "center")
            msg_y = bottom - 3 * lh
        msg_chars = min(44, cols)
        self.msg = Widget(p, m + (cols - msg_chars) // 2 * cw, msg_y, msg_chars, "center")
        self.widgets = (self.mode, self.link, self.batt, self.gps, self.mid, self.msg)
        self.cols, self.cw, self.ch = cols, cw, ch

    def invalidate(self):
        self.painter.clear_cache()
        for w in self.widgets:
            w.last = ()

    def draw(self, veh, link, now):
        st = self.style
        tele = now - veh.t_any < 3.0

        # Flight mode and armed state, as a coloured badge.
        if not tele:
            self.mode.set([(" NO TELEMETRY ", WHITE, PILL_AMBER)])
        else:
            self.mode.set([(veh.mode or "?", WHITE), ("  ", WHITE),
                           (" ARMED " if veh.armed else " DISARMED ", WHITE,
                            PILL_RED if veh.armed else PILL_GREEN)])

        # Video link: best antenna RSSI, FEC-recovered and lost packets per second.
        if now - link.t > 3.0:
            self.link.set([(" NO VIDEO LINK ", WHITE, PILL_RED)])
        else:
            r = link.rssi
            rc = GREEN if r is not None and r > -70 else (AMBER if r is not None and r > -80 else RED)
            self.link.set([(I_SIGNAL, rc), (" %s" % (r if r is not None else "--"), WHITE), ("dBm", DIM),
                           ("  FEC ", DIM), ("%d" % link.fec, AMBER if link.fec else WHITE),
                           ("  LOST ", DIM), ("%d" % link.lost, RED if link.lost else WHITE)])

        if not tele:
            veh.cells = 0        # maybe a new pack next
            self.batt.set(None)
            self.mid.set(None)
            self.gps.set(None)
        else:
            spans = []
            pct, est = veh.batt, False
            if st.batt_type != "auto" or pct is None:
                cells = st.batt_cells
                if not cells and veh.volt is not None and veh.volt >= 2.5:
                    # highest count the voltage needs (4.35 V/cell), kept as the pack drains
                    veh.cells = max(veh.cells, int(math.ceil(veh.volt / 4.35)))
                    cells = veh.cells
                pct, est = volt_pct(veh.volt, cells, st.batt_type == "liion"), True
            if pct is not None:
                bc = GREEN if pct > 30 else (AMBER if pct > 15 else RED)
                spans += [(I_BATT, bc), ((" ~%d" if est else " %d") % pct, bc), ("%", DIM)]
            if veh.volt is not None:
                spans += [("  %.1f" % veh.volt, WHITE), ("V", DIM)]
            if veh.curr is not None:
                spans += [("  %.1f" % veh.curr, WHITE), ("A", DIM)]
            if spans and spans[0][0].startswith("  "):
                spans[0] = (I_BATT + " " + spans[0][0][2:], spans[0][1])
            self.batt.set(spans or None)

            mid = []
            if veh.rel_alt is not None:
                v, u = st.dist(veh.rel_alt)
                mid += [(I_ALT, ACCENT), (" " + v, WHITE), (u, DIM)]
            if veh.climb is not None:
                v, u = st.climb(veh.climb)
                mid += [("  ", WHITE), (I_UP if veh.climb >= 0 else I_DOWN, ACCENT), (v, WHITE), (u, DIM)]
            if veh.gspd is not None:
                v, u = st.gspeed(veh.gspd)
                mid += [("  ", WHITE), (I_SPEED, ACCENT), (" " + v, WHITE), (u, DIM)]
            d = veh.home_dist()
            if d is not None:
                v, u = st.dist(d)
                mid += [("  ", WHITE), (I_HOME, ACCENT), (" " + v, WHITE), (u, DIM)]
            self.mid.set(mid or None)

            if veh.fix is None:
                self.gps.set(None)
            else:
                fixs = {0: "NO GPS", 1: "NO FIX", 2: "2D"}.get(veh.fix, "3D")
                col = RED if veh.fix < 2 else (AMBER if veh.fix == 2 else GREEN)
                self.gps.set([(I_GPS, col), (" %s " % (veh.sats if veh.sats is not None else "-"), WHITE),
                              (fixs, col)])

        if veh.msg and now - veh.msg_t < 6.0:
            sev = veh.msg_sev
            if sev <= 3:
                self.msg.set([(" " + veh.msg + " ", WHITE, PILL_RED)])
            elif sev == 4:
                self.msg.set([(" " + veh.msg + " ", WHITE, PILL_AMBER)])
            else:
                self.msg.set([(veh.msg, WHITE)])
        else:
            self.msg.set(None)


def demo_values(veh, link, now, t0):
    k = now - t0
    veh.t_hb = veh.t_any = now
    veh.armed = int(k / 10) % 2 == 1
    veh.mode = ["LOITER", "ALT HOLD", "RTL", "POSHOLD"][int(k / 5) % 4]
    veh.volt = 16.8 - (k % 60) / 60.0 * 2.6
    veh.curr = 8 + 6 * math.sin(k)
    veh.batt = int(100 - (k % 60) / 60.0 * 90)
    veh.fix, veh.sats = (3, 14) if int(k / 7) % 3 else (2, 5)
    veh.rel_alt = 25 + 10 * math.sin(k / 4)
    veh.gspd = abs(8 * math.sin(k / 6))
    veh.climb = 2 * math.cos(k / 4)
    veh.home, veh.lat, veh.lon = (0.0, 0.0), 0.0, (k % 60) * 2e-5
    if int(k) % 20 < 6:
        veh.msg, veh.msg_t, veh.msg_sev = "Demo: Solo-NG OSD", now, 6
    link.rssi, link.fec, link.lost, link.t = -48 - int(k % 30), int(k) % 4, int(k / 13) % 2, now


# ------------------------------------------------------------------ main

def conf_mtime():
    try:
        return os.path.getmtime(CONF)
    except OSError:
        return 0.0


def main():
    cfg = load_conf()
    demo = "--demo" in sys.argv
    fb = Framebuffer(cfg["SPLASH"])
    stop = []

    def on_signal(sig, frm):
        stop.append(sig)
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    try:
        fb.set_video(False)
        scr = Screen(fb, Style(cfg))
        irq_last = vpu_irqs()
        irq_t = 0.0

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", int(cfg["OSD_PORT"])))
        sock.setblocking(0)
        veh = Vehicle(int(cfg["TARGET_SYSID"]))
        link = LinkStats(cfg["LOG_DIR"] + "/wfb_rx-video.log")
        log("osd up: mavlink udp %s, %d cols of %dx%d, units %s/%s, box %d/16"
            % (cfg["OSD_PORT"], scr.cols, scr.cw, scr.ch, scr.style.dist_u, scr.style.speed_u,
               scr.style.level))
        next_draw = 0.0
        next_alpha = 0.0
        t0 = time.time()
        mt = conf_mtime()

        while not stop:
            try:
                while True:
                    veh.feed(sock.recv(4096))
            except socket.error:
                pass
            now = time.time()
            if now < next_draw:
                time.sleep(0.05)
                continue
            next_draw = now + 0.2
            link.poll()

            # Video decoding? (VPU interrupts moving in the last second)
            irq = vpu_irqs()
            if irq != irq_last:
                irq_last, irq_t = irq, now
            if fb.set_video(now - irq_t < 1.0):
                log("video %s" % ("on: colour key" if fb.video else "off: splash"))
                scr.invalidate()      # redraw everything on the new background
            if now >= next_alpha:
                # mfw_v4lsink may reset the blending when it (re)starts; re-assert.
                # Also pick up a changed look from the settings page.
                next_alpha = now + 2.0
                try:
                    fb.blend()
                except IOError:
                    pass
                m2 = conf_mtime()
                if m2 != mt:
                    mt = m2
                    try:
                        new = Screen(fb, Style(load_conf()))
                    except (ImportError, ValueError) as e:
                        log("new OSD settings not usable: %s" % e)
                    else:
                        scr = new
                        fb.set_video(fb.video, force=True)   # wipe the old layout
                        log("OSD settings changed: text %s, units %s/%s, box %d/16"
                            % (scr.style.size, scr.style.dist_u, scr.style.speed_u, scr.style.level))

            if demo:
                demo_values(veh, link, now, t0)
            scr.draw(veh, link, now)
    finally:
        log("osd stopping")
        fb.restore()


if __name__ == "__main__":
    main()
