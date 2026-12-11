#!/usr/bin/env python3
"""
Re-brand the stock Artoo STM32 firmware (artoo_4.0.0.bin) by patching only
data: image assets and string literals. No code is recompiled, so the
program bytes stay identical to the stock binary.

  --image ASSET=PATH[@LEVELS]   replace an image asset (e.g. Icon_Solo_Startup_Logo,
                                Icon_SoloWhite). Its RLE data is rewritten in place
                                (must be no longer than the stock data) and the
                                width/height in its ImageAsset struct updated. Only
                                colours already in the asset's palette (PaletteA or
                                PaletteB, shared with other images) can be used; the
                                image is mapped to the nearest one. @LEVELS quantises
                                each channel to N levels first, for a smaller RLE.
  --string OLD=NEW              replace a NUL-terminated string literal in place;
                                NEW must not be longer than OLD.

How the stock assets are found: the OpenSolo-4.0.0 sources
(artoo/resources/assets.cfg + images) are re-encoded the way
artoo/tools/assetgen.py does it (Python 2 tool, re-implemented here) to get
each palette, which must occur exactly once in the .bin. The ImageAsset
struct is the one with the stock width/height whose palette pointer leads to
that palette; its RLE stream must decode to exactly width*height pixels.
Every changed byte is checked to lie inside a patched region.

Usage (WSL2, python3 + Pillow):
  python3 artoo-splash-patch.py --src ~/artoo-fw/OpenSolo/artoo \
      --bin artoo_4.0.0.bin --out artoo_4.0.0-solo-ng.bin \
      --image Icon_Solo_Startup_Logo=logo.png@4 --image Icon_SoloWhite=icon.png@4 \
      --string "for Solo=for link" --preview-dir build/out/artoo
"""
import argparse, configparser, hashlib, itertools, os, struct, sys
from PIL import Image, ImageDraw, ImageFont

FLASH_BASE = 0x08000000
ALPHA_KEY = 0x3D3D
DISPLAY_W, DISPLAY_H = 320, 240


def ili9341(p):
    r, g, b, a = p
    if a == 0:
        return ALPHA_KEY
    return (b & 0xf8) << 8 | ((g & 0xfc) << 3) | ((r & 0xf8) >> 3)


def rgb565_to_rgb(c):
    # inverse of ili9341(): bits 15-11 = blue, 10-5 = green, 4-0 = red
    return ((c & 0x1f) << 3, ((c >> 5) & 0x3f) << 2, ((c >> 11) & 0x1f) << 3)


def rle(indices):
    """Same encoding as assetgen.py rle()."""
    out, singles = [], []

    def flush():
        out.append((len(singles) - 1) & 0xff)
        out.extend(singles)

    for val, grp in itertools.groupby(indices):
        n = len(list(grp))
        if n == 1:
            singles.append(val)
            if len(singles) == 128:
                flush(); singles = []
        else:
            if singles:
                flush(); singles = []
            while n > 0:
                seg = min(128, n); n -= seg
                out.append((1 - seg) & 0xff)
                out.append(val)
    if singles:
        flush()
    out.append(0x80)  # EOF (-128)
    return bytes(out)


def rle_decode(buf, off=0):
    """Return (pixel indices, length of the RLE stream incl. EOF)."""
    pix, i = [], off
    while buf[i] != 0x80:
        n = buf[i]; i += 1
        if n < 128:
            pix.extend(buf[i:i + n + 1]); i += n + 1
        else:
            pix.extend([buf[i]] * (257 - n)); i += 1
    return pix, i + 1 - off


def load_cfg(src):
    cfgfile = os.path.join(src, "resources", "assets.cfg")
    cfg = configparser.RawConfigParser(strict=False)
    cfg.optionxform = str
    cfg.read(cfgfile)
    return cfg, os.path.dirname(cfgfile)


def stock_palettes(cfg, base):
    """{asset name: (section lut, (w, h))} for every image asset."""
    assets = {}
    for s in cfg.sections():
        if not s.startswith("Images "):
            continue
        lut = [ALPHA_KEY]
        for name, value in cfg.items(s):
            img = Image.open(os.path.join(base, value)).convert("RGBA")
            idx = []
            for p in img.getdata():
                px = ili9341(p)
                if px not in lut:
                    lut.append(px)
                idx.append(lut.index(px))
            assets[name] = (lut, img.size, idx)
    return assets


def find_once(blob, needle, what):
    i = blob.find(needle)
    if i < 0 or blob.find(needle, i + 1) >= 0:
        sys.exit("%s: expected exactly one match in the .bin, got %s" %
                 (what, "none" if i < 0 else "several"))
    return i


def locate_asset(blob, name, lut, size, ref_idx):
    pal_off = find_once(blob, struct.pack("<%dH" % len(lut), *lut), name + " palette")
    ow, oh = size
    cands = []
    for i in range(0, len(blob) - 16, 4):
        w, h, fmt, res, dptr, pptr = struct.unpack_from("<HHBBxxII", blob, i)
        if (w, h, res) != (ow, oh, 0) or not FLASH_BASE <= pptr < FLASH_BASE + len(blob) - 4:
            continue
        if struct.unpack_from("<I", blob, pptr - FLASH_BASE)[0] != FLASH_BASE + pal_off:
            continue
        data_off = dptr - FLASH_BASE
        pix, n = rle_decode(blob, data_off)
        if len(pix) != ow * oh:
            continue
        # Same-sized images share a palette (e.g. Solo_White/Solo_Green):
        # pick by how many pixels match the stock PNG.
        match = sum(1 for a, b in zip(pix, ref_idx) if a == b) / float(ow * oh)
        cands.append((match, i, data_off, n))
    cands.sort(reverse=True)
    if not cands or cands[0][0] < 0.99 or (len(cands) > 1 and cands[1][0] > 0.9):
        sys.exit("%s not found uniquely: %s" % (name, [(round(c[0], 3), hex(c[1])) for c in cands]))
    match, hdr_off, data_off, n = cands[0]
    print("%s: matched %.1f%% of stock pixels%s" % (name, 100 * match,
          "" if len(cands) == 1 else ", next candidate %.1f%%" % (100 * cands[1][0])))
    return hdr_off, data_off, n


def encode_new(path, lut, levels=0):
    img = Image.open(path).convert("RGBA")
    if levels > 1:
        step = 255.0 / (levels - 1)
        img = Image.eval(img, lambda v: int(round(round(v / step) * step)))
    w, h = img.size
    if w > DISPLAY_W or h > DISPLAY_H:
        sys.exit("image %dx%d is larger than the display" % (w, h))
    colours = [(i, rgb565_to_rgb(c)) for i, c in enumerate(lut) if c != ALPHA_KEY]
    cache, idx = {}, []
    for p in img.getdata():
        if p[3] < 128:
            idx.append(0)  # LUT entry 0 is the alpha key (transparent)
            continue
        rgb = p[:3]
        if rgb not in cache:
            cache[rgb] = min(colours, key=lambda ic: sum((a - b) ** 2 for a, b in zip(ic[1], rgb)))[0]
        idx.append(cache[rgb])
    return (w, h), idx


def asset_image(rle_bytes, w, h, lut):
    pix = rle_decode(rle_bytes)[0]
    assert len(pix) == w * h
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    for k, v in enumerate(pix):
        if v:
            img.putpixel((k % w, k // w), rgb565_to_rgb(lut[v]) + (255,))
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="OpenSolo artoo/ dir at tag OpenSolo-4.0.0")
    ap.add_argument("--bin", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--image", action="append", default=[], metavar="ASSET=PATH[@LEVELS]")
    ap.add_argument("--string", action="append", default=[], metavar="OLD=NEW")
    ap.add_argument("--preview-dir", help="write PNG mock-ups of the splash and waiting screens")
    a = ap.parse_args()

    cfg, base = load_cfg(a.src)
    assets = stock_palettes(cfg, base)
    blob = bytes(open(a.bin, "rb").read())
    out = bytearray(blob)
    allowed = []      # (start, end) byte ranges we may change
    drawn = {}        # asset -> (PIL image) after patching, for previews
    strings = {}

    for spec in a.image:
        name, rest = spec.split("=", 1)
        path, _, lv = rest.partition("@")
        if name not in assets:
            sys.exit("unknown image asset %s" % name)
        lut, size, ref_idx = assets[name]
        hdr_off, data_off, n = locate_asset(blob, name, lut, size, ref_idx)
        (nw, nh), idx = encode_new(path, lut, int(lv or 0))
        new = rle(idx)
        print("%s: stock %dx%d %d bytes at 0x%05x (struct 0x%05x) -> %dx%d %d bytes, %d colours"
              % (name, size[0], size[1], n, data_off, hdr_off, nw, nh, len(new), len(set(idx))))
        if len(new) > n:
            sys.exit("%s does not fit: %d > %d bytes" % (name, len(new), n))
        out[data_off:data_off + n] = new + bytes(n - len(new))
        out[hdr_off:hdr_off + 4] = struct.pack("<HH", nw, nh)
        allowed += [(data_off, data_off + n), (hdr_off, hdr_off + 4)]
        drawn[name] = asset_image(new, nw, nh, lut)

    for spec in a.string:
        old, new = spec.split("=", 1)
        if len(new) > len(old):
            sys.exit("string %r is longer than %r" % (new, old))
        o = old.encode() + b"\0"
        off = find_once(blob, o, "string %r" % old)
        if off == 0 or blob[off - 1] != 0:
            sys.exit("string %r may be tail-shared with another string" % old)
        out[off:off + len(o)] = new.encode() + bytes(len(o) - len(new))
        allowed.append((off, off + len(o)))
        strings[old] = new
        print("string %r -> %r at 0x%05x" % (old, new, off))

    diff = [i for i in range(len(out)) if out[i] != blob[i]]
    stray = [i for i in diff if not any(s <= i < e for s, e in allowed)]
    assert not stray and len(out) == len(blob), stray[:10]
    open(a.out, "wb").write(out)
    print("wrote %s: %d bytes changed, all inside patched data; md5 %s"
          % (a.out, len(diff), hashlib.md5(out).hexdigest()))

    if a.preview_dir:
        previews(a.preview_dir, cfg, base, drawn, strings)


def previews(d, cfg, base, drawn, strings):
    """Mock-ups using the same font file and positions as the firmware."""
    green, white = (0, 200, 0), (255, 255, 255)
    if "Icon_Solo_Startup_Logo" in drawn:   # ui_splash.cpp
        img = drawn["Icon_Solo_Startup_Logo"]
        c = Image.new("RGB", (DISPLAY_W, DISPLAY_H), 0)
        c.paste(img, (DISPLAY_W // 2 - img.width // 2, DISPLAY_H // 2 - img.height // 2), img)
        ImageDraw.Draw(c).rectangle([0, DISPLAY_H - 4, DISPLAY_W // 2, DISPLAY_H], fill=green)
        c.save(os.path.join(d, "artoo-splash-preview.png"))
    if "Icon_SoloWhite" in drawn:           # Ui::drawWaitingForSolo
        img = drawn["Icon_SoloWhite"]
        c = Image.new("RGB", (DISPLAY_W, DISPLAY_H), 0)
        c.paste(img, (DISPLAY_W // 2 - img.width // 2, 55), img)
        opts = dict(kv.strip().split("=") for kv in
                    cfg.get("Fonts", "HelveticaNeueLTProLightLargeWhiteOnBlack").split(","))
        font = ImageFont.truetype(os.path.join(base, opts["path"]), int(opts["size"]))
        first, rest = strings.get("waiting ", "waiting "), strings.get("for Solo", "for Solo")
        w1, w2 = font.getlength(first), font.getlength(rest)
        x = DISPLAY_W / 2 - (w1 + w2) / 2
        dr = ImageDraw.Draw(c)
        dr.text((x, 130), first, font=font, fill=green)
        dr.text((x + w1, 130), rest, font=font, fill=white)
        c.save(os.path.join(d, "artoo-waiting-preview.png"))


if __name__ == "__main__":
    main()
