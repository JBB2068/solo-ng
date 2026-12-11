#!/usr/bin/env python3
"""Build the OSD bitmap fonts: target-root/opt/solo-openipc/bin/osd_font_{s,m,l}.py.

Artoo has no fonts and no PIL, so the HDMI OSD (bin/osd.py, Python 2.7) uses
pre-rendered glyph coverage maps. Run in WSL from the repo root:

    python3 scripts/host/make-osd-font.py            # all three sizes
    python3 scripts/host/make-osd-font.py m 26       # one size: name, px

Glyphs: ASCII 32..126, the degree sign in the chr(127) slot, then OSD icons
from chr(128) on (see ICONS; osd.py uses the same numbers). Text is rendered
from DejaVu Sans Mono Bold; the icons are drawn here. For each glyph two
coverage maps (0..255) are stored: the fill and a 2-pixel outline (dilated
fill), so text stays readable over any video. DejaVu fonts are under the
Bitstream Vera / DejaVu license, which allows redistributing derived bitmaps;
the notice is kept in the output.
"""
import base64
import sys
import zlib

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
OUT = "target-root/opt/solo-openipc/bin/osd_font_%s.py"
SIZES = {"s": 20, "m": 26, "l": 34}
PAD = 2  # outline width

# chr(128 + i): name. Keep in step with ICON_* in bin/osd.py.
ICONS = ["battery", "gps", "home", "signal", "up", "down", "temp", "alt", "speed"]


def draw_icon(d, name, box, lw):
    """Draw one icon in white into box = (x0, y0, x1, y1) (cap-height area)."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    cx = (x0 + x1) / 2.0
    if name == "battery":
        bw = max(6, int(w * 0.62))
        bx0 = int(cx - bw / 2.0)
        bx1 = bx0 + bw
        nub = max(2, lw)
        d.rectangle([int(cx - bw / 4.0), y0, int(cx + bw / 4.0), y0 + nub], fill=255)
        d.rectangle([bx0, y0 + nub, bx1, y1], outline=255, width=lw)
        # three charge bars
        inner_top = y0 + nub + lw + 1
        inner_h = (y1 - lw - 1) - inner_top
        for i in range(3):
            t = inner_top + int(inner_h * i / 3.0) + 1
            b = inner_top + int(inner_h * (i + 1) / 3.0) - 1
            if b > t:
                d.rectangle([bx0 + lw + 1, t, bx1 - lw - 1, b], fill=255)
    elif name == "gps":
        r = min(w, h) / 2.0 - lw / 2.0
        cy = (y0 + y1) / 2.0
        d.ellipse([cx - r * 0.7, cy - r * 0.7, cx + r * 0.7, cy + r * 0.7], outline=255, width=lw)
        d.ellipse([cx - lw, cy - lw, cx + lw, cy + lw], fill=255)
        d.line([cx, cy - r - 1, cx, cy - r * 0.7], fill=255, width=lw)
        d.line([cx, cy + r * 0.7, cx, cy + r + 1], fill=255, width=lw)
        d.line([cx - r - 1, cy, cx - r * 0.7, cy], fill=255, width=lw)
        d.line([cx + r * 0.7, cy, cx + r + 1, cy], fill=255, width=lw)
    elif name == "home":
        roof = y0 + h * 0.45
        d.polygon([(x0, roof), (cx, y0), (x1, roof)], fill=255)
        d.rectangle([x0 + w * 0.15, roof, x1 - w * 0.15, y1], fill=255)
        d.rectangle([cx - w * 0.12, y1 - h * 0.32, cx + w * 0.12, y1], fill=0)
    elif name == "signal":
        n = 4
        gap = max(1, int(w * 0.08))
        bw = (w - gap * (n - 1)) / float(n)
        for i in range(n):
            bx = x0 + i * (bw + gap)
            top = y1 - h * (i + 1) / float(n)
            d.rectangle([bx, top, bx + bw - 1, y1], fill=255)
    elif name in ("up", "down"):
        head = h * 0.5
        if name == "up":
            d.polygon([(x0, y0 + head), (cx, y0), (x1, y0 + head)], fill=255)
            d.rectangle([cx - lw, y0 + head - 1, cx + lw, y1], fill=255)
        else:
            d.polygon([(x0, y1 - head), (cx, y1), (x1, y1 - head)], fill=255)
            d.rectangle([cx - lw, y0, cx + lw, y1 - head + 1], fill=255)
    elif name == "temp":
        br = max(3, w * 0.4)
        tw = max(2, w * 0.2)
        d.rounded_rectangle([cx - tw - lw / 2.0, y0, cx + tw + lw / 2.0, y1 - br], radius=tw, outline=255, width=lw)
        d.ellipse([cx - br, y1 - 2 * br, cx + br, y1], fill=255)
        d.rectangle([cx - tw / 2.0, y0 + h * 0.35, cx + tw / 2.0, y1 - br], fill=255)
    elif name == "alt":
        d.polygon([(x0, y1), (x0 + w * 0.38, y0 + h * 0.15), (x0 + w * 0.62, y0 + h * 0.55),
                   (x0 + w * 0.78, y0 + h * 0.35), (x1, y1)], fill=255)
    elif name == "speed":
        r = w / 2.0
        cy = y1 - h * 0.18
        d.arc([cx - r, cy - r, cx + r, cy + r], 180, 360, fill=255, width=lw)
        d.line([cx, cy, cx + r * 0.6, cy - r * 0.6], fill=255, width=lw)
        d.line([x0, cy + lw, x1, cy + lw], fill=255, width=max(1, lw // 2))
        d.ellipse([cx - lw, cy - lw, cx + lw, cy + lw], fill=255)
    else:
        raise ValueError(name)


def build(name, size):
    font = ImageFont.truetype(FONT, size)
    chars = [chr(c) for c in range(32, 127)] + ["°"]
    asc, desc = font.getmetrics()
    cw = max(int(round(font.getlength(c))) for c in chars)
    W, H = cw + 2 * PAD, asc + desc + 2 * PAD
    lw = max(2, int(round(size / 9.0)))
    # Icons sit on the baseline and are as tall as a capital letter.
    cap_top = PAD + font.getbbox("H")[1]
    box = (PAD, cap_top - 1, W - PAD - 1, PAD + asc)

    fill_all = bytearray()
    outl_all = bytearray()
    for i in range(len(chars) + len(ICONS)):
        im = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(im)
        if i < len(chars):
            d.text((PAD, PAD), chars[i], font=font, fill=255)
        else:
            draw_icon(d, ICONS[i - len(chars)], box, lw)
        ol = im.filter(ImageFilter.MaxFilter(2 * PAD + 1))
        fill_all += im.tobytes()
        outl_all += ol.tobytes()

    count = len(chars) + len(ICONS)
    data = base64.b64encode(zlib.compress(bytes(fill_all) + bytes(outl_all), 9)).decode()
    lines = [data[i:i + 100] for i in range(0, len(data), 100)]
    out = OUT % name
    with open(out, "w", newline="\n") as f:
        f.write("# Generated by scripts/host/make-osd-font.py - do not edit.\n")
        f.write("# Glyphs rendered from DejaVu Sans Mono Bold %dpx. DejaVu fonts: Copyright (c) 2003 Bitstream,\n" % size)
        f.write("# Inc.; DejaVu changes are in the public domain. Bitstream Vera license applies to the glyphs.\n")
        f.write("# Characters: ASCII 32..126, the degree sign as chr(127), icons from chr(128):\n")
        f.write("# %s\n" % " ".join(ICONS))
        f.write("W = %d\nH = %d\nFIRST = 32\nCOUNT = %d\n" % (W, H, count))
        f.write("DATA = (\n")
        for l in lines:
            f.write('    "%s"\n' % l)
        f.write(")\n")
    print("wrote %s: %d glyphs %dx%d, %d bytes base64" % (out, count, W, H, len(data)))
    return out


if __name__ == "__main__":
    if len(sys.argv) == 3:
        build(sys.argv[1], int(sys.argv[2]))
    else:
        for n, s in sorted(SIZES.items(), key=lambda kv: kv[1]):
            build(n, s)
