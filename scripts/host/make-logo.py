#!/usr/bin/env python3
"""
Build the Solo-NG logo as plain SVG (text converted to outlines, so it needs
no font to display): the green Solo triangle followed by the "SOLO-NG" wordmark ("NG" in green).

The triangle is the one from the Solo's own boot logo ("OPEN SOLO 4" on the
controller screen): a right-angled triangle, right angle top-left, in the
Solo's green #70D800. The wordmark is set in Roboto Bold (Apache 2.0), the
font family the controller firmware already uses.

Usage (WSL2, python3 + fontTools):
  python3 scripts/host/make-logo.py --font ~/artoo-fw/OpenSolo/artoo/resources/fonts/Roboto-Bold.ttf \
      --out-dir assets/brand
Writes:
  solo-ng-logo.svg        triangle + white wordmark (for dark backgrounds)
  solo-ng-logo-dark.svg   triangle + near-black wordmark (for light backgrounds)
  solo-ng-mark.svg        triangle alone (icons, favicons)
Options --text / --accent-from let you try variants, e.g. --text Solo-NG, or --accent-from -1 for an all-white wordmark.
"""
import argparse, os
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.boundsPen import BoundsPen

GREEN = "#70D800"     # sampled from the stock Solo boot logo
WHITE = "#FFFFFF"
INK = "#1A1A1A"


def text_paths(font_path, text, size):
    """Return [(svg path d, x0, x1)] per glyph, baseline at y=0, and total advance."""
    f = TTFont(font_path)
    gs = f.getGlyphSet()
    cmap = f.getBestCmap()
    upm = f["head"].unitsPerEm
    s = size / float(upm)
    # Plain advance widths (no GPOS kerning) look fine for this word.
    out, x = [], 0.0
    for ch in text:
        g = cmap[ord(ch)]
        pen = SVGPathPen(gs)
        # font units are y-up; SVG is y-down
        gs[g].draw(TransformPen(pen, (s, 0, 0, -s, x, 0)))
        bp = BoundsPen(gs)
        gs[g].draw(bp)
        x0 = x + (bp.bounds[0] * s if bp.bounds else 0)
        x1 = x + (bp.bounds[2] * s if bp.bounds else 0)
        out.append((pen.getCommands(), x0, x1))
        x += gs[g].width * s
    cap = f["OS/2"].sCapHeight * s
    return out, x, cap


def logo_svg(font, text, colour, accent_from, tri_scale=1.0, gap=0.25):
    size = 100.0
    glyphs, adv, cap = text_paths(font, text, size)
    T = cap * tri_scale                     # triangle leg length
    tx = T + cap * gap                       # text starts after the triangle
    base = T / 2 + cap / 2                   # text vertically centred on the triangle
    lead = glyphs[0][1]                      # remove the first glyph's side bearing
    W = tx + glyphs[-1][2] - lead
    H = T
    parts = ['<polygon fill="%s" points="0,0 %.2f,0 0,%.2f"/>' % (GREEN, T, T)]
    for i, (d, x0, x1) in enumerate(glyphs):
        c = GREEN if accent_from >= 0 and i >= accent_from else colour
        parts.append('<path fill="%s" transform="translate(%.2f %.2f)" d="%s"/>'
                     % (c, tx - lead, base, d))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %.2f %.2f" width="%.0f" height="%.0f">\n'
            '<title>Solo-NG</title>\n%s\n</svg>\n' % (W, H, W, H, "\n".join(parts)))


def mark_svg():
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100">\n'
            '<title>Solo-NG</title>\n<polygon fill="%s" points="0,0 100,0 0,100"/>\n</svg>\n' % GREEN)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--font", required=True, help="Roboto-Bold.ttf")
    ap.add_argument("--out-dir", default="assets/brand")
    ap.add_argument("--text", default="SOLO-NG")
    ap.add_argument("--accent-from", type=int, default=5,
                    help="colour glyphs from this index on in green (default 5: the NG; -1 for none)")
    ap.add_argument("--prefix", default="solo-ng")
    ap.add_argument("--tri-scale", type=float, default=1.0,
                    help="triangle leg length as a multiple of the cap height (1.0 = text height)")
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    files = {
        "%s-logo.svg" % a.prefix: logo_svg(a.font, a.text, WHITE, a.accent_from, a.tri_scale),
        "%s-logo-dark.svg" % a.prefix: logo_svg(a.font, a.text, INK, a.accent_from, a.tri_scale),
        "%s-mark.svg" % a.prefix: mark_svg(),
    }
    for name, svg in files.items():
        p = os.path.join(a.out_dir, name)
        with open(p, "w") as fh:
            fh.write(svg)
        print("wrote", p)


if __name__ == "__main__":
    main()
