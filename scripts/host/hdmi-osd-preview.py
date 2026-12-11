#!/usr/bin/env python3
"""Render the panel OSD (build/hdmi_osd, SoloWebUtility2's hdmi_osd with the
Solo-NG additions) to PNGs on the PC, with demo values over a sample frame.

Builds the native binary first (make in build/hdmi_osd), then for each look
writes an openipc.conf-style settings file and runs
    hdmi_osd --demo --once --alpha key --ppm ... --bg ...
which shows the plane the way the IPU does in colour-key mode (keyed-out
pixels, panels over the panel shade, the whole plane at OSD_OPACITY).
Run in WSL from the repo root:

    python3 scripts/host/hdmi-osd-preview.py OUTDIR [VIDEO.png]
"""
import os
import subprocess
import sys

from PIL import Image, ImageDraw

W, H = 1280, 720
SRC = "build/hdmi_osd"

LOOKS = [
    ("default", {}),
    ("small-grey-imperial", {"OSD_TEXT_SIZE": "s", "OSD_BG": "grey", "OSD_UNITS": "imperial"}),
    ("large-blue-90", {"OSD_TEXT_SIZE": "l", "OSD_BG": "blue", "OSD_OPACITY": "90",
                       "OSD_SPEED_UNIT": "ms"}),
    ("no-panels-100", {"OSD_BG": "none", "OSD_OPACITY": "100"}),
]
DEFAULTS = {"OSD_OPACITY": "65", "OSD_TEXT_SIZE": "m", "OSD_BG": "dark", "OSD_UNITS": "metric",
            "OSD_DIST_UNIT": "", "OSD_SPEED_UNIT": "", "OSD_TEMP_UNIT": ""}


def sample_video():
    """A sky / horizon / ground frame (same as osd-preview.py)."""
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
    for i in range(14):
        x = i * 100 - 40
        d.polygon([(x, H), (x + 160, int(H * 0.55)), (x + 220, int(H * 0.55)), (x + 120, H)],
                  fill=(95, 140, 70) if i % 2 else (120, 160, 80))
    d.ellipse([980, 80, 1120, 220], fill=(255, 245, 210))
    return im


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    subprocess.check_call(["make", "-s", "-C", SRC, "hdmi_osd"])
    video = Image.open(sys.argv[2]).convert("RGB").resize((W, H)) if len(sys.argv) > 2 else sample_video()
    bg = os.path.join(out, "bg.ppm")
    video.save(bg)
    env = dict(os.environ, HDMI_OSD_DEMO_T="13")   # armed, RTL, a message on screen
    shots = []
    for name, ov in LOOKS:
        conf = os.path.join(out, "look-%s.conf" % name)
        vals = dict(DEFAULTS, **ov)
        with open(conf, "w") as f:
            f.write("".join('%s="%s"\n' % kv for kv in vals.items()))
        ppm = os.path.join(out, "hdmi-osd-%s.ppm" % name)
        subprocess.check_call([os.path.join(SRC, "hdmi_osd"), "--demo", "--once", "--alpha", "key",
                               "--sniff-port", "0", "--extras-port", "0", "--settings", conf,
                               "--disable-file", "/nonexistent", "--cable-file", "/nonexistent",
                               "--ppm", ppm, "--bg", bg], env=env)
        im = Image.open(ppm).convert("RGB")
        p = os.path.join(out, "hdmi-osd-%s.png" % name)
        im.save(p)
        os.remove(ppm)
        os.remove(conf)
        shots.append(im)
        print("wrote", p)
    os.remove(bg)
    sheet = Image.new("RGB", (W, H * len(shots)))
    for i, im in enumerate(shots):
        sheet.paste(im, (0, H * i))
    sheet.save(os.path.join(out, "hdmi-osd-looks.png"))
    print("wrote", os.path.join(out, "hdmi-osd-looks.png"))


if __name__ == "__main__":
    main()
