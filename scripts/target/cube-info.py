#!/usr/bin/env python
# cube-info.py   (runs on the Solo, stock Python 2.7; started by setup-controller.ps1)
# Asks the flight controller (Cube) who it is, over the Solo's own telemetry link, and prints
#   ARMED=0|1|?    BOARD=black|green|?    plus the texts it answered
# It only sends "repeat your start-up banner" (MAV_CMD_DO_SEND_BANNER); nothing is changed.
# ArduPilot for ChibiOS names its board there: "CubeSolo 003C0043 ..." or "CubeGreen-solo ...".
# 3DR's own firmware and ArduCopter 3.5 don't: then BOARD=?.
import sys
import time

from pymavlink import mavutil

m = mavutil.mavlink_connection("udpout:127.0.0.1:14560", source_system=250)
armed, board, texts = "?", "?", []
end = time.time() + 12
ask = 0
while time.time() < end and not (armed != "?" and board != "?"):
    if time.time() >= ask:
        m.mav.command_long_send(1, 1, 42428, 0, 0, 0, 0, 0, 0, 0, 0)
        ask = time.time() + 3
    x = m.recv_match(type=["HEARTBEAT", "STATUSTEXT"], blocking=True, timeout=1)
    if x is None or x.get_srcSystem() != 1 or x.get_srcComponent() != 1:
        continue
    if x.get_type() == "HEARTBEAT":
        armed = "1" if x.base_mode & 128 else "0"
        continue
    t = str(x.text).rstrip("\0")
    if t not in texts:
        texts.append(t)
    if t.startswith("CubeGreen"):
        board = "green"
    elif t.startswith("CubeSolo") or t.startswith("CubeBlack"):
        board = "black"
print("ARMED=" + armed)
print("BOARD=" + board)
for t in texts:
    print("TEXT " + t)
sys.exit(0 if armed != "?" else 1)