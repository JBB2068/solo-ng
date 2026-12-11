#!/usr/bin/env python3
"""Render the HDMI settings menu (bin/menu.py drawn by build/hdmi_osd) to PNGs on the PC,
over the demo OSD and a sample frame. Uses the real menu code with sample settings,
Solo values and ArduPilot parameters (no controller needed). Run in WSL from the repo root:

    python3 scripts/host/hdmi-menu-preview.py OUTDIR [VIDEO.png]
"""
import importlib.util
import os
import struct
import subprocess
import sys
import types

from PIL import Image

SRC = "build/hdmi_osd"
HERE = os.path.dirname(os.path.abspath(__file__))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fake_settings_server():
    """Just enough of web/settings_server.py (Python 2 only) for the menu to read values."""
    ss = types.ModuleType("settings_server")
    conf = {"CHANNEL": "161", "LINK_ID": "7669206", "BANDWIDTH": "HT20", "LINK_PROFILE": "3",
            "FEC_ADAPT": "1", "OSD_UNITS": "metric", "OSD_SPEED_UNIT": "kmh", "OSD_TEXT_SIZE": "m",
            "OSD_BG": "dark", "OSD_OPACITY": "65", "VEHICLE": "solo", "IDLE_SLEEP_MIN": "10",
            "MODE_BUTTONS": "fly.press:LOITER rtl.press:RTL loiter.press:BRAKE a.press:ALT_HOLD"}
    ss.read_conf = lambda: dict(conf)
    ss.wfb_stats = lambda p: {"pkt": {"fec_rec": "3", "lost": "0"}, "ant": {"0": {"rssi_avg": "-58"}}}

    def settings_view(cfg):
        mb = dict((b, {"press": "", "short": "", "long": ""}) for b in ("fly", "rtl", "loiter", "a", "b"))
        for item in cfg.get("MODE_BUTTONS", "").split():
            k, v = item.split(":")
            b, t = k.split(".")
            mb[b][t] = v
        return {"MODE_BUTTONS": mb}
    ss.settings_view = settings_view
    return ss


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    sys.modules["settings_server"] = fake_settings_server()
    M = load("menu", os.path.join(HERE, "..", "..", "target-root/opt/solo-openipc/bin/menu.py"))
    prev = load("hdmi_osd_preview", os.path.join(HERE, "hdmi-osd-preview.py"))
    subprocess.check_call(["make", "-s", "-C", SRC, "hdmi_osd"])
    video = Image.open(sys.argv[2]).convert("RGB").resize((1280, 720)) if len(sys.argv) > 2 else prev.sample_video()
    bg = os.path.join(out, "bg.ppm")
    video.save(bg)

    m = M.Menu(dict(M.DEFAULTS, **M.ss.read_conf()))
    m.is_open = True
    solo = M.Mav(1, 191)
    ap = M.Mav(1, 1)
    now = 1000.0
    m.on_mav(b"".join(solo.frame(252, 44, struct.pack("<Ii10s", 0, v, ("AIR%d" % n).encode()))
                      for n, v in [(1, 1), (2, 2500000), (3, 30), (4, 24), (5, -1), (6, 812), (7, 1048576)])
             + solo.frame(251, 170, struct.pack("<If10s", 0, 84.0, b"CPU_TEMP")), now)
    params = [("RTL_ALT", 1500, 4), ("RTL_LOIT_TIME", 5000, 6), ("LAND_SPEED", 50, 4), ("WPNAV_SPEED", 500, 9),
              ("LOIT_SPEED", 1250, 9), ("PILOT_SPEED_UP", 250, 4), ("PILOT_SPEED_DN", 0, 4),
              ("ANGLE_MAX", 3000, 4), ("FENCE_ENABLE", 1, 2), ("FENCE_ALT_MAX", 100, 9),
              ("FENCE_RADIUS", 300, 9), ("FS_GCS_ENABLE", 1, 2), ("RC_OVERRIDE_TIME", 3, 9)]
    m.on_mav(b"".join(ap.frame(22, 220, struct.pack("<fHH16sB", v, 900, i, n.encode(), t))
                      for i, (n, v, t) in enumerate(params)), now)
    shots = []

    def shot(name, setup):
        m.page, m.stack, m.sel, m.top, m.staged, m.status = "main", [], 0, 0, {}, ("", "")
        setup()
        txt = os.path.join(out, "menu-%s.txt" % name)
        with open(txt, "wb") as f:
            f.write(M.raw(m.render(now)))
        ppm = os.path.join(out, "menu-%s.ppm" % name)
        env = dict(os.environ, HDMI_OSD_DEMO_T="2")
        subprocess.check_call([os.path.join(SRC, "hdmi_osd"), "--demo", "--once", "--alpha", "key",
                               "--sniff-port", "0", "--extras-port", "0", "--settings", "/nonexistent",
                               "--disable-file", "/nonexistent", "--cable-file", "/nonexistent",
                               "--ppm", ppm, "--bg", bg, "--menu-file", txt], env=env)
        p = os.path.join(out, "hdmi-menu-%s.png" % name)
        Image.open(ppm).convert("RGB").save(p)
        os.remove(ppm)
        os.remove(txt)
        print("wrote", p)

    def osd():
        m.stack, m.page, m.sel = [("main", 2, 0)], "osd", 2
        m.say("Speed: km/h", "g", now)

    def solo_page():
        m.stack, m.page, m.sel = [("main", 1, 0)], "solo", 1
        m.staged = {"VIDEO_BITRATE": "3000000"}

    def params_page():
        m.stack, m.page, m.sel = [("main", 6, 0)], "params", 0
        m.staged = {"RTL_ALT": 2000}

    def camera_page():
        m.camera, m.pages = True, M.build_pages(True)
        m.cam = {"video0.size": "1280x720", "video0.fps": "60", "video0.bitrate": "3000",
                 "video0.gopSize": "1", "video0.rcMode": "cbr", "video0.codec": "h264",
                 "image.mirror": "false", "image.flip": "false", "wireless.txpower": "40",
                 "broadcast.mcs_index": "1", "wireless.channel": "161", "wireless.width": "20",
                 "temp": "61.5"}
        m.stack, m.page, m.sel = [("main", 1, 0)], "camera", 2
        m.staged = {"video0.bitrate": "5000"}

    shot("main", lambda: None)
    shot("osd", osd)
    shot("solo", solo_page)
    shot("params", params_page)
    shot("camera", camera_page)
    os.remove(bg)


if __name__ == "__main__":
    main()
