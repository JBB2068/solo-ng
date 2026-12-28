#!/usr/bin/env python3
"""The Wi-Fi link panel's numbers (bin/stock_menu.py WifiLink) from made-up "iw station get"
answers. stock_menu.py is Python 2 only, so its WifiLink class is taken out and run alone.

    python3 scripts/host/test-wifi-link.py
"""
import os
import re
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = open(os.path.join(HERE, "..", "..", "target-root", "opt", "solo-openipc", "bin", "stock_menu.py")).read()
CLASS = re.search(r"^class WifiLink\(object\):.*?(?=^\S)", SRC, re.S | re.M).group(0)

ARP = """IP address       HW type     Flags       HW address            Mask     Device
10.1.1.114       0x1         0x2         02:00:00:00:00:14     *        wlan0-ap
10.1.1.10        0x1         0x2         02:00:00:00:00:10     *        wlan0-ap
"""
STA = """Station 02:00:00:00:00:10 (on wlan0-ap)
	inactive time:	10 ms
	rx packets:	51425
	tx packets:	%d
	tx retries:	%d
	tx failed:	%d
	signal:  	-28 [-33, -29] dBm
	signal avg:	%d [-31, -28] dBm
	tx bitrate:	%s MBit/s MCS 15 short GI
"""


class FakePopen(object):
    answer, calls = "", []

    def __init__(self, argv, **kw):
        FakePopen.calls.append(argv)

    def communicate(self):
        return FakePopen.answer, ""


def load(arp):
    ns = {"subprocess": type("S", (), {"Popen": FakePopen, "PIPE": subprocess.PIPE}), "SOLO_IP": "10.1.1.10",
          "open": lambda p: iter(arp.splitlines(True)), "IOError": IOError}
    exec(CLASS, ns)
    return ns["WifiLink"]()


class WifiLinkTest(unittest.TestCase):
    def setUp(self):
        FakePopen.calls = []

    def test_values_and_deltas(self):
        w = load(ARP)
        FakePopen.answer = STA % (1000, 50, 2, -26, "144.4")
        self.assertEqual(w.sample(0), "-26,144,0,0")            # first: no deltas yet
        self.assertEqual(FakePopen.calls[0], ["iw", "dev", "wlan0-ap", "station", "get", "02:00:00:00:00:10"])
        FakePopen.answer = STA % (1200, 90, 5, -71, "13.0")
        self.assertEqual(w.sample(1), "-71,13,20,3")           # 40 retries in 200, 3 failed

    def test_counters_reset(self):
        w = load(ARP)
        FakePopen.answer = STA % (1000, 50, 2, -40, "65.0")
        w.sample(0)
        FakePopen.answer = STA % (10, 1, 0, -40, "65.0")       # re-associated: counters from 0
        self.assertEqual(w.sample(1), "-40,65,0,0")

    def test_no_solo(self):
        self.assertEqual(load(ARP.splitlines(True)[0] + ARP.splitlines(True)[1]).sample(0), "none")
        self.assertEqual(FakePopen.calls, [])

    def test_solo_left(self):
        w = load(ARP)
        FakePopen.answer = ""                                   # iw: station not found
        self.assertEqual(w.sample(0), "none")
        self.assertIsNone(w.sta)


if __name__ == "__main__":
    unittest.main()
