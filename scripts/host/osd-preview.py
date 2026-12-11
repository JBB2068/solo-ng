#!/usr/bin/env python3
"""Render the HDMI OSD (target-root/opt/solo-openipc/bin/osd.py) to PNGs on the PC.

Runs the real osd.py drawing code (Painter, Widget, Screen) on an in-memory
RGB565 framebuffer with demo values, then shows the video through the colour key
the way the i.MX6 IPU does: every pure-black pixel is replaced by a sample frame.
Run in WSL (osd.py imports fcntl) from the repo root:

    python3 scripts/host/osd-preview.py OUTDIR [VIDEO.png]

Writes one PNG per look in OUTDIR plus osd-looks.png (all of them).
"""
import os
import sys
import time

from PIL import Image, ImageDraw

sys.path.insert(0, "target-root/opt/solo-openipc/bin")
import osd  # noqa: E402

W, H = 1280, 720

LOOKS = [
    ("default", {}),
    ("small-no-box", {"OSD_TEXT_SIZE": "s", "OSD_BG": "none"}),
    ("large-blue-75", {"OSD_TEXT_SIZE": "l", "OSD_BG": "blue", "OSD_BG_OPACITY": "75"}),
    ("imperial-grey-100", {"OSD_UNITS": "imperial", "OSD_BG": "grey", "OSD_BG_OPACITY": "100"}),
]


class FakeFB(osd.Framebuffer):
    def __init__(self):
        self.w, self.h, self.stride = W, H, W * 2
        self.mm = bytearray(W * H * 2)
        self.splash = None
        self.video = None

    def blend(self):
        pass


def sample_video():
    """A sky / horizon / ground frame, so the dithered boxes show against detail."""
    im = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(im)
    for y in range(H):
        if y < H * 0.55:
            t = y / (H * 0.55)
            c = (int(90 + 100 * t), int(150 + 70 * t), int(230 - 10 * t))
        else:
            t = (y - H * 0.55) / (H * 0.45)
            c = (int(70 - 30 * t), int(120 - 40 * t), int(60 - 20 * t))
        d.line([(0, y), (W, y)], fill=c)
    for i in range(14):   # fields
        x = i * 100 - 40
        d.polygon([(x, H), (x + 160, int(H * 0.55)), (x + 220, int(H * 0.55)), (x + 120, H)],
                  fill=(95, 140, 70) if i % 2 else (120, 160, 80))
    d.ellipse([980, 80, 1120, 220], fill=(255, 245, 210))
    return im


def to_image(fb, video):
    px = video.load()
    out = Image.new("RGB", (W, H))
    o = out.load()
    mm = fb.mm
    for y in range(H):
        row = y * fb.stride
        for x in range(W):
            v = mm[row + 2 * x] | (mm[row + 2 * x + 1] << 8)
            if v == 0:
                o[x, y] = px[x, y]
            else:
                o[x, y] = (((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31)
    return out


def render(overrides, video, t):
    cfg = dict(osd.DEFAULTS)
    cfg.update(overrides)
    fb = FakeFB()
    fb.set_video(True)
    scr = osd.Screen(fb, osd.Style(cfg))
    veh = osd.Vehicle(1)
    link = osd.LinkStats("/nonexistent")
    osd.demo_values(veh, link, t, t - 13.0)   # armed, a message on screen
    veh.msg, veh.msg_t, veh.msg_sev = "EKF variance", t, 4
    scr.draw(veh, link, t)
    return to_image(fb, video)


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    video = Image.open(sys.argv[2]).convert("RGB").resize((W, H)) if len(sys.argv) > 2 else sample_video()
    t = time.time()
    shots = []
    for name, ov in LOOKS:
        im = render(ov, video, t)
        p = os.path.join(out, "osd-%s.png" % name)
        im.save(p)
        shots.append((name, im))
        print("wrote", p)
    sheet = Image.new("RGB", (W, H * len(shots)))
    for i, (name, im) in enumerate(shots):
        sheet.paste(im, (0, H * i))
    sheet.save(os.path.join(out, "osd-looks.png"))
    print("wrote", os.path.join(out, "osd-looks.png"))


if __name__ == "__main__":
    main()
