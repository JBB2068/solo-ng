#!/usr/bin/env python3
# Make a source build draw exactly what the stock 4.0.0 firmware draws.
#
# assetgen.py under Python 3 and a current Pillow/FreeType renders the fonts a little
# differently, and walks the images in another order (Python 2 dicts were unordered),
# so the palettes come out in another order. Rather than chase that, this script takes
# every image, glyph and palette from the stock firmware binary and writes them into
# the generated src/resources-gen.cpp, matched by size and by decoding and comparing
# the pixels:
#
#   stockassets.py <stock artoo.bin> <src/resources-gen.cpp>    (rewrites it in place)
#
# It refuses (exit 1) if any asset has no clear match.
import re
import struct
import sys

BASE = 0x08000000


def rle_decode(buf, off, npix):
    """Decode one RLE stream (assetgen.rle) from buf at off -> (indices, end)."""
    out = []
    while True:
        h = buf[off]
        off += 1
        if h == 0x80:
            break
        if h < 0x80:
            out.extend(buf[off:off + h + 1])
            off += h + 1
        else:
            out.extend([buf[off]] * (1 - (h - 256)))
            off += 1
        if len(out) > npix:
            return None, off
    return out, off


class Stock:
    def __init__(self, path):
        self.b = open(path, "rb").read()

    def ptr(self, v):
        o = v - BASE
        return o if 0 <= o < len(self.b) else None

    def palette(self, poff):
        cptr, maxidx = struct.unpack_from("<IB", self.b, poff)
        c = self.ptr(cptr)
        if c is None:
            return None
        return list(struct.unpack_from("<%dH" % (maxidx + 1), self.b, c))

    def decode(self, dptr, npix):
        d = self.ptr(dptr)
        if d is None:
            return None, None
        try:
            px, end = rle_decode(self.b, d, npix)
        except IndexError:
            return None, None
        if px is None or len(px) != npix:
            return None, None
        return px, self.b[d:end]

    def images(self):
        """All plausible ImageAsset structs: (w, h, fmt=1, 0, data*, palette*)."""
        found = []
        for o in range(0, len(self.b) - 16, 4):
            # ImageAsset: u16 w, u16 h, u8 fmt, u8 res, (2 pad), ptr data, ptr palette
            w, h, fmt, res, dp, pp = struct.unpack_from("<HHBBxxII", self.b, o)
            if fmt != 1 or res != 0 or not (0 < w <= 320 and 0 < h <= 240):
                continue
            p = self.ptr(pp)
            if p is None:
                continue
            pal = self.palette(p)
            if not pal:
                continue
            px, raw = self.decode(dp, w * h)
            if px is None or max(px) >= len(pal):
                continue
            found.append(dict(off=o, w=w, h=h, pal_off=p, pal=pal, raw=raw,
                              rgb=[pal[i] for i in px]))
        return found

    def fonts(self):
        """FontAsset: u8 count, asc, desc, fmt=1, char start, u8 0, u16 0, glyphs*, palette*."""
        found = []
        for o in range(0, len(self.b) - 16, 4):
            n, asc, desc, fmt, start, r0, r1, gp, pp = struct.unpack_from("<BBBBBBHII", self.b, o)
            if fmt != 1 or r0 or r1 or not (0 < n <= 128) or not (32 <= start < 128):
                continue
            g, p = self.ptr(gp), self.ptr(pp)
            if g is None or p is None:
                continue
            pal = self.palette(p)
            if not pal:
                continue
            glyphs = []
            for i in range(n):
                dptr, gw, gh = struct.unpack_from("<IBB", self.b, g + 8 * i)
                px, raw = self.decode(dptr, gw * gh)
                if px is None or max(px or [0]) >= len(pal):
                    break
                glyphs.append(dict(w=gw, h=gh, raw=raw, rgb=[pal[k] for k in px]))
            if len(glyphs) != n:
                continue
            found.append(dict(off=o, n=n, asc=asc, desc=desc, start=chr(start),
                              pal_off=p, pal=pal, glyphs=glyphs))
        return found


def arr_bytes(body):
    return bytes(int(x, 16) for x in re.findall(r"0x[0-9a-fA-F]+", body))


def pixdiff(a, b):
    """Mean per-pixel RGB565 difference (0 = identical)."""
    if len(a) != len(b):
        return 1e9
    def ch(p):
        return ((p >> 11) & 31) * 8, ((p >> 5) & 63) * 4, (p & 31) * 8
    s = 0
    for x, y in zip(a, b):
        if x != y:
            s += sum(abs(i - j) for i, j in zip(ch(x), ch(y)))
    return s / float(len(a) or 1)


def main():
    stock = Stock(sys.argv[1])
    cpp_path = sys.argv[2]
    cpp = open(cpp_path).read()

    data = {n: arr_bytes(b) for n, b in re.findall(r"static const uint8_t (\w+)_data\[\] = \{([^}]*)\};", cpp)}
    pals = {n: [int(x, 16) for x in re.findall(r"0x[0-9a-fA-F]+", b)]
            for n, b in re.findall(r"static const uint16_t (\w+)_data\[\] = \{([^}]*)\};", cpp)}
    imgs = re.findall(r"extern const Gfx::ImageAsset (\w+) = \{\s*(\d+), // width\s*(\d+), // height"
                      r"[^}]*?&(\w+),\s*\};", cpp)
    fonts = re.findall(r"extern const Gfx::FontAsset (\w+) = \{\s*(\d+), // glyphCount\s*(\d+), // ascent"
                       r"\s*(\d+), // descent[^}]*?'(.)', // start_ch[^}]*?&(\w+),\s*\};", cpp)

    def ours(name, w, h, pal):
        px, _ = rle_decode(data[name], 0, w * h)
        return [pals[pal][i] for i in px]

    if len(sys.argv) > 3:
        # only assets the linker keeps (--gc-sections drops the rest, in stock too)
        import subprocess
        nm = subprocess.check_output(["arm-none-eabi-nm", sys.argv[3]]).decode()
        kept = set(l.split()[-1] for l in nm.splitlines())
        imgs = [i for i in imgs if i[0] in kept]
        fonts = [f for f in fonts if f[0] in kept]
        print("linked: %d images, %d fonts" % (len(imgs), len(fonts)))

    s_imgs, s_fonts = stock.images(), stock.fonts()
    print("stock: %d images, %d fonts found" % (len(s_imgs), len(s_fonts)))
    pal_map = {}     # our palette name -> stock palette offset
    stock_pal = {}   # stock palette offset -> colours
    new_data = {}    # array name -> stock bytes
    glyph_wh = {}    # glyph array name -> (w, h)
    font_metrics = {}
    bad = []

    def use_pal(our, s_off, s_pal, what):
        if pal_map.setdefault(our, s_off) != s_off:
            bad.append("%s: palette %s maps to stock 0x%x and 0x%x (%d / %d colours)"
                       % (what, our, pal_map[our], s_off, len(stock_pal[pal_map[our]]), len(s_pal)))
        stock_pal[s_off] = s_pal

    for name, w, h, pal in imgs:
        w, h = int(w), int(h)
        mine = ours(name, w, h, pal)
        cands = sorted((pixdiff(mine, s["rgb"]), i) for i, s in enumerate(s_imgs) if (s["w"], s["h"]) == (w, h))
        if not cands or cands[0][0] > 2.0:
            bad.append("image %s %dx%d: no match (%s)" % (name, w, h, cands[:2]))
            continue
        s = s_imgs[cands[0][1]]
        new_data[name] = s["raw"]
        use_pal(pal, s["pal_off"], s["pal"], name)

    # Fonts: score every (ours, stock) pair, then assign one-to-one, best first.
    # Some fonts render identically (same face/size, "#fff" vs "#ffffff"); there the
    # palette shared with another font decides, so each of our palettes keeps one stock one.
    scores = []
    for fi, (name, n, asc, desc, start, pal) in enumerate(fonts):
        gnames = re.findall(r"\{ (%s_glyph_\w+)_data, (\d+), (\d+) \}" % name, cpp)
        for i, s in enumerate(s_fonts):
            if s["n"] != int(n) or s["start"] != start:
                continue
            sc = 0.0
            for (gname, gw, gh), sg in zip(gnames, s["glyphs"]):
                gw, gh = int(gw), int(gh)
                sc += abs(gw - sg["w"]) + abs(gh - sg["h"])
                if (gw, gh) == (sg["w"], sg["h"]):
                    sc += pixdiff(ours(gname, gw, gh, pal), sg["rgb"]) / 5.0
            scores.append((sc, fi, i))
    scores.sort()
    font_pick = {}
    taken = set()
    font_pal = {}
    # palettes the images already fixed
    for sc, fi, i in scores:
        name, pal = fonts[fi][0], fonts[fi][5]
        if fi in font_pick or i in taken:
            continue
        p_off = s_fonts[i]["pal_off"]
        if font_pal.get(pal, p_off) != p_off or (p_off in font_pal.values() and font_pal.get(pal) != p_off):
            continue
        font_pick[fi] = (sc, i)
        taken.add(i)
        font_pal[pal] = p_off

    for fi, (name, n, asc, desc, start, pal) in enumerate(fonts):
        n = int(n)
        gnames = re.findall(r"\{ (%s_glyph_\w+)_data, (\d+), (\d+) \}" % name, cpp)
        best = font_pick.get(fi)
        if best is None or best[0] > 4.0 * n:
            bad.append("font %s: no match (score %s)" % (name, best))
            continue
        s = s_fonts[best[1]]
        print("font %-42s <- stock 0x%05x  score %.1f  asc/desc %d/%d -> %d/%d"
              % (name, s["off"], best[0], int(asc), int(desc), s["asc"], s["desc"]))
        for (gname, _, _), sg in zip(gnames, s["glyphs"]):
            new_data[gname] = sg["raw"]
            glyph_wh[gname] = (sg["w"], sg["h"])
        font_metrics[name] = (s["asc"], s["desc"])
        use_pal(pal, s["pal_off"], s["pal"], name)

    if bad:
        print("\n".join(bad))
        sys.exit(1)

    def fmt_bytes(bs):
        return "".join(("\n    " if i % 10 == 0 else "") + "0x%02x, " % c for i, c in enumerate(bs))

    def fmt_words(ws):
        return "".join(("\n    " if i % 10 == 0 else "") + "0x%04x, " % c for i, c in enumerate(ws))

    for name, raw in new_data.items():
        cpp = re.sub(r"(static const uint8_t %s_data\[\] = \{)[^}]*\};" % name,
                     lambda m: m.group(1) + fmt_bytes(raw) + "\n};", cpp)
    for gname, (gw, gh) in glyph_wh.items():
        cpp = re.sub(r"\{ %s_data, \d+, \d+ \}" % gname, "{ %s_data, %d, %d }" % (gname, gw, gh), cpp)
    for name, (asc, desc) in font_metrics.items():
        cpp = re.sub(r"(Gfx::FontAsset %s = \{\s*\d+, // glyphCount\s*)\d+, // ascent\s*\d+, // descent" % name,
                     lambda m: m.group(1) + "%d, // ascent\n    %d, // descent" % (asc, desc), cpp)
    for pname, off in pal_map.items():
        cols = stock_pal[off]
        cpp = re.sub(r"(static const uint16_t %s_data\[\] = \{)[^}]*\};" % pname,
                     lambda m: m.group(1) + fmt_words(cols) + "\n};", cpp)
        cpp = re.sub(r"(Gfx::ImagePalette %s = \{\s*%s_data,\s*)\d+, // maxIdx" % (pname, pname),
                     lambda m: m.group(1) + "%d, // maxIdx" % (len(cols) - 1), cpp)
    unused = set(pals) - set(pal_map)
    open(cpp_path, "w").write(cpp)
    print("replaced %d arrays, %d palettes%s" % (len(new_data), len(pal_map),
          ("; unused palettes left as built: " + ",".join(sorted(unused))) if unused else ""))


main()
