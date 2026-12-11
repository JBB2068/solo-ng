#!/usr/bin/env python
# /opt/solo-openipc/bin/hdmi_banner.py  (stock Python 2.7 only)
#
# A status band at the bottom of the HDMI splash, for stock mode (mode_watch.py).
# In stock mode nothing else draws on the HDMI output (it shows the Solo-NG boot
# splash on fb0), and the controller's own screen (STM32) shows no free text
# until a Solo is paired. So the mode and the last message go here.
# mode_watch.py only draws while no Solo-NG / camera session runs (video and the
# OSD own fb0 then); stop-video.sh puts the plain splash back when one ends.
#
#   python hdmi_banner.py "line 1" ["line 2"]    draw (for testing)
#   python hdmi_banner.py --clear                 splash only

import fcntl
import mmap
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import osd      # fb ioctl numbers, Font, rgb565, colours, splash loader

BOX = (18, 20, 26)
PAD = 14
NLINES = 2


class Banner(object):
    def __init__(self, dev="/dev/fb0"):
        self.font = osd.Font("l")
        self.dev = dev
        self.boxpx = osd.rgb565(BOX)
        self.rows = None        # the last band drawn: list of row bytes
        self.lines = None

    def _open(self):
        fd = os.open(self.dev, os.O_RDWR)
        try:
            v = struct.unpack("<40I", fcntl.ioctl(fd, osd.FBIOGET_VSCREENINFO, "\0" * 160))
            w, h, bpp = v[0], v[1], v[6]
            fix = fcntl.ioctl(fd, osd.FBIOGET_FSCREENINFO, "\0" * 68)
            stride = struct.unpack_from("<I", fix, 44)[0]
            if bpp != 16:
                raise RuntimeError("fb0 is %d bpp" % bpp)
            mm = mmap.mmap(fd, stride * h, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        except Exception:
            os.close(fd)
            raise
        return fd, mm, w, h, stride

    def _band_h(self):
        return NLINES * self.font.h + (NLINES + 1) * PAD

    def _render(self, lines, w):
        bh = self._band_h()
        rows = [bytearray(self.boxpx * w) for _ in range(bh)]
        fw = self.font.w
        for i, (text, colour) in enumerate(lines[:NLINES]):
            text = text[:(w - 2 * PAD) // fw]
            x0 = (w - len(text) * fw) // 2
            ty = PAD + i * (self.font.h + PAD)
            for n, ch in enumerate(text):
                gx = (x0 + n * fw) * 2
                for gy, grow in enumerate(self.font.glyph(ch, colour)):
                    r = rows[ty + gy]
                    for k, p in enumerate(grow):
                        if p is not None:
                            r[gx + 2 * k:gx + 2 * k + 2] = p
        return [bytes(r) for r in rows]

    def draw(self, lines, force=False):
        """lines: [(text, (r, g, b)), ...]. Renders only when they change; writes
        the band every call (cheap), so it comes back if something drew over it."""
        fd, mm, w, h, stride = self._open()
        try:
            if force or lines != self.lines or self.rows is None:
                self.rows, self.lines = self._render(lines, w), list(lines)
            y0 = h - len(self.rows)
            for j, r in enumerate(self.rows):
                o = (y0 + j) * stride
                mm[o:o + len(r)] = r
        finally:
            mm.close()
            os.close(fd)

    def clear(self):
        """Put the splash back under the band."""
        fd, mm, w, h, stride = self._open()
        try:
            splash = osd.load_splash(osd.DEFAULTS["SPLASH"], w, h)
            for y in range(h - self._band_h(), h):
                o = y * stride
                mm[o:o + 2 * w] = splash[y * w * 2:(y + 1) * w * 2] if splash else "\0\0" * w
        finally:
            mm.close()
            os.close(fd)
        self.rows = self.lines = None


if __name__ == "__main__":
    b = Banner()
    if sys.argv[1:] == ["--clear"]:
        b.clear()
    else:
        args = sys.argv[1:] or ["test"]
        b.draw([(args[0], osd.WHITE)] + [(a, osd.AMBER) for a in args[1:2]])
