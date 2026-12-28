#!/usr/bin/env python3
"""The HDMI menu in normal Solo mode (bin/menu.py --stock): its pages, the Controller buttons page
and what it saves, Calibration and Status, with a pretend Solo. Nothing is sent anywhere.

    python3 scripts/host/test-stock-menu.py
"""
import importlib.util
import os
import struct
import sys
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(HERE, "..", "..", "target-root", "opt", "solo-openipc", "bin")
CONF = {"VEHICLE": "solo", "MENU_BUTTON": "preset1", "OSD_UNITS": "metric"}


def load():
    ss = types.ModuleType("settings_server")
    ss.read_conf, ss.validate = lambda: dict(CONF), lambda d: d
    ss.write_conf = CONF.update
    sys.modules["settings_server"] = ss
    sys.argv = ["menu.py", "--stock"]
    spec = importlib.util.spec_from_file_location("menu", os.path.join(BIN, "menu.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


M = load()


class StockMenu(unittest.TestCase):
    def setUp(self):
        self.solo = {"SOLO_BTN_A": "s1", "SOLO_BTN_B": "m5", "SOLO_A_SHORT": "m-1", "SOLO_A_LONG": "f13",
                     "SOLO_B_SHORT": "m-1", "SOLO_B_LONG": "m6"}
        self.spawned = []

        def clicks(values=None, timeout=2.0):
            self.solo.update(values or {})
            return dict((k, v) for k, v in self.solo.items() if k in M.SOLO_BTN)

        def holds(values=None):
            self.solo.update(values or {})
            return dict((k, v) for k, v in self.solo.items() if k in M.solo_holds.KEYS)
        M.solo_buttons, M.solo_holds.get, M.solo_holds.set_holds = clicks, holds, holds
        M.spawn = self.spawned.append
        M.log = lambda s: None
        CONF.update(MENU_BUTTON="preset1", VEHICLE="solo")
        self.m = M.Menu(dict(M.DEFAULTS, **CONF))
        self.m.open(time.time())
        time.sleep(0.05)                  # the holds come from a thread

    def page(self, name):
        self.m.go(name)
        return [it.title if isinstance(it, M.Page) else it.label for it in self.m.items()]

    def row(self, label):
        i = [getattr(it, "label", "") for it in self.m.items()].index(label)
        self.m.sel = i
        return self.m.items()[i]

    def test_main_page(self):
        text = self.m.render()
        for name in ("Controller buttons", "Calibration", "Last position", "Controller"):
            self.assertIn(name, text.replace("\t", " "))

    def test_every_page_draws(self):
        for p in M.build_pages(False):
            if p not in ("camera", "video", "buttons", "plane_buttons"):
                self.m.go(p)
                self.assertTrue(self.m.render().startswith("MENU\nT\t"), p)

    def test_buttons_shown(self):
        labels = self.page("solo_buttons")
        self.assertEqual(labels, ["A click", "A short hold", "A long hold", "B click", "B short hold", "B long hold",
                                  "This menu (hold)", "Save"])
        t = self.m.render()
        for s in ("A click\tOrbit shot", "A long hold\tGripper close", "B long hold\tRTL", "This menu (hold)\tPreset 1"):
            self.assertIn(s, t)

    def test_buttons_saved_on_the_solo(self):
        self.page("solo_buttons")
        now = time.time()
        self.row("A click"); self.m.change(1, now)
        self.row("B long hold"); self.m.change(1, now)
        self.assertEqual((self.solo["SOLO_BTN_A"], self.solo["SOLO_B_LONG"]), ("s1", "m6"))   # not before Save
        self.m.pause_save(now)
        self.assertEqual((self.solo["SOLO_BTN_A"], self.solo["SOLO_B_LONG"]), ("s2", "m21"))
        self.assertEqual((self.m.staged, self.m.status[0]), ({}, "Saved on the Solo"))

    def test_menu_button(self):
        self.page("solo_buttons")
        self.row("This menu (hold)"); self.m.change(1, time.time()); self.m.pause_save(time.time())
        self.assertEqual((CONF["MENU_BUTTON"], self.m.status[0], self.spawned), ("preset2", "Saved", []))

    def test_power_on_choice(self):
        self.page("ctrl")
        self.row("At power-on"); self.m.change(1, time.time()); self.m.pause_save(time.time())
        self.assertEqual((CONF["VEHICLE"], self.m.status[0]), ("ask", "Saved: next power-on"))

    def test_solo_refuses(self):
        self.page("solo_buttons")
        M.solo_buttons = lambda values=None, timeout=2.0: {"SOLO_BTN_A": "s1"}
        self.row("A click"); self.m.change(1, time.time()); self.m.pause_save(time.time())
        self.assertEqual(self.m.status[0], "The Solo did not take it")
        self.assertIn("SOLO_BTN_A", self.m.staged)

    def test_messages_bar(self):
        self.page("osd")
        self.row("Messages bar"); self.m.change(1, time.time())
        self.assertEqual(CONF["OSD_MESSAGES"], "0")

    def test_link_panel(self):
        self.page("osd")
        self.row("Wi-Fi link panel"); self.m.change(1, time.time())
        self.assertEqual(CONF["OSD_LINK"], "0")

    def test_parameters(self):
        self.assertIn("Radio loss action", self.page("params"))

    def test_status(self):
        ap = M.Mav(1, 1)
        hb = ap.frame(0, 50, struct.pack("<IBBBBB", 21, 2, 3, 81, 4, 3))
        sysst = ap.frame(1, 124, struct.pack("<IIIHHhHHHHHHb", 0, 0, 0, 0, 15800, 120, 0, 0, 0, 0, 0, 0, 77))
        gps = ap.frame(24, 24, struct.pack("<QiiiHHHHBB", 0, 1, 2, 3, 80, 90, 0, 0, 3, 14))
        v2 = ap.frame2(24, 24, struct.pack("<QiiiHHHHBB", 0, 1, 2, 3, 80, 90, 0, 0, 6, 17))
        self.m.on_mav(hb + sysst + gps, time.time())
        self.page("status")
        t = self.m.render()
        for s in ("Vehicle\tdisarmed, SMART RTL", "Battery\t15.8 V, 77 %", "GPS\t3D, 14 sats"):
            self.assertIn(s, t)
        self.m.on_mav(v2, time.time())
        self.assertIn("GPS\tRTK fixed, 17 sats", self.m.render())
        self.m.close(); self.m.veh = {}
        self.m.on_mav(sysst, time.time())
        self.assertEqual(self.m.veh, {})             # closed: not even read

    def test_calibration(self):
        self.m.on_mav(M.Mav(1, 1).frame(0, 50, struct.pack("<IBBBBB", 5, 2, 3, 81, 4, 3)), time.time())
        self.assertEqual(self.page("calib"), ["Status", "Level (flat surface)", "IMU (6 sides)", "Compass (rotate)",
                                              "Reboot autopilot"])

    def sim(self):
        """A pretend autopilot: hb() = heartbeat, sent() = the commands that went up."""
        ap, m = M.Mav(1, 1), self.m
        hb = lambda t, armed=0: m.on_mav(ap.frame(0, 50, struct.pack("<IBBBBB", 5, 2, 3, 81 | armed, 4, 3)), t)

        def sent():
            c = [struct.unpack("<H", f[34:36])[0] for k, f in m.out if k == "mav" and bytearray(f)[5] == 76]
            m.out[:] = []
            return c
        msg = lambda i, extra, p, t: m.on_mav(ap.frame(i, extra, p), t)
        self.page("calib")
        return hb, sent, msg

    def restart(self, hb, sent, t, what):
        self.assertEqual((self.m.cal.state, self.m.alive(), sent()), ("restarting", "alive restart", []))
        hb(t + 1); self.m.tick(t + 1)
        self.assertEqual(sent(), [])
        hb(t + 2); self.m.tick(t + 2.1)
        self.assertEqual(sent(), [246])
        self.m.on_mav(M.Mav(1, 1).frame(77, 143, struct.pack("<HB", 246, 0)), t + 2.2)
        for i in range(3, 12):
            self.m.tick(t + i)                        # quiet for longer than "Lost the vehicle"
        self.assertEqual((sent(), self.m.cal.state), ([], "restarting"))
        self.assertNotIn("Cancel", self.m.render(t + 12))
        hb(t + 14)
        self.assertEqual((self.m.cal.state, self.m.cal.msg, self.m.alive()),
                         ("done", what + ". The autopilot has restarted", "alive"))

    def test_imu_then_restart(self):
        hb, sent, msg = self.sim()
        t = time.time()
        hb(t); self.m.cal_do("accel", t)
        self.assertEqual((sent(), self.m.alive()), ([241], "alive busy"))
        pos = lambda p: struct.pack("<7fHBBB", p, 0, 0, 0, 0, 0, 0, 42429, 255, 190, 0)
        for side in range(1, 7):
            msg(76, 152, pos(side), t); hb(t)
            self.assertEqual(self.m.cal.state, "side")
            self.m.cal_do("next", t)
        sent()
        msg(76, 152, pos(16777215), t)
        msg(253, 83, struct.pack("<B50s", 5, b"Calibration successful"), t)     # the same again as a text
        self.restart(hb, sent, t, "IMU calibrated")

    def test_compass_then_restart(self):
        hb, sent, msg = self.sim()
        t = time.time()
        hb(t); self.m.cal_do("mag", t); sent()
        for i in range(0, 300, 5):                    # five minutes without a button
            hb(t + i); self.m.tick(t + i)
            msg(191, 92, struct.pack("<3f5B10s", 0, 0, 0, 0, 1, 2, 1, i // 3, b""), t + i)
            self.assertEqual(self.m.alive(), "alive busy")
        self.m.close(); self.m.open(t + 300)
        self.assertEqual(self.m.page, "calib")
        msg(192, 36, struct.pack("<10f4B", *([1.0] * 10 + [0, 1, 4, 1])), t + 300)
        self.restart(hb, sent, t + 300, "Compass calibrated")

    def test_level_then_restart_and_by_hand(self):
        hb, sent, msg = self.sim()
        t = time.time()
        hb(t); self.m.cal_do("level", t); sent()
        msg(77, 143, struct.pack("<HB", 241, 0), t)
        self.restart(hb, sent, t, "Level saved")
        t += 20
        hb(t); self.m.cal_do("reboot", t)
        self.assertEqual(sent(), [246])
        msg(77, 143, struct.pack("<HB", 246, 0), t); hb(t + 9)
        self.assertEqual(self.m.cal.msg, "The autopilot has restarted")

    def test_calibration_fails_no_restart(self):
        hb, sent, msg = self.sim()
        t = time.time()
        hb(t); self.m.cal_do("mag", t); sent()
        msg(192, 36, struct.pack("<10f4B", *([1.0] * 10 + [0, 1, 5, 0])), t); self.m.tick(t + 5)
        self.assertEqual((self.m.cal.state, sent(), self.m.alive()), ("failed", [], "alive"))

    def test_never_restarts_armed_or_for_ever(self):
        hb, sent, msg = self.sim()
        t = time.time()
        hb(t); self.m.cal_do("level", t); sent(); msg(77, 143, struct.pack("<HB", 241, 0), t)
        hb(t + 1, 128); self.m.tick(t + 3)
        self.assertEqual((self.m.cal.state, sent()), ("done", []))
        hb(t + 4); self.m.cal_do("level", t + 4); sent(); msg(77, 143, struct.pack("<HB", 241, 0), t + 4)
        self.m.tick(t + 7); self.m.tick(t + 60)
        self.assertEqual(self.m.cal.state, "failed")


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])