#!/bin/sh
# /opt/solo-openipc/demo-idle-screen.sh - try a Solo-NG idle screen (no reflash).
# Sends a DISARMED "ground station idle" vehicle presence to the stm32 daemon
# (UDP 5015, SoloLink LinkPacket) so the screen leaves "Waiting for Solo", and
# sets the top-bar shot text and A/B labels over TCP 5016. Prints any MAVLink
# the STM32 sends back. Usage: SECS=60 TEXT="Solo-NG GS" sh demo-idle-screen.sh
SECS=${SECS:-60}
TEXT=${TEXT:-Solo-NG GS}
python - "$SECS" "$TEXT" <<'EOF'
import socket, struct, sys, time, select
from pymavlink.dialects.v10 import ardupilotmega as mav
secs, text = int(sys.argv[1]), sys.argv[2][:20]
v = mav.MAVLink(None, 1, 1)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("127.0.0.1", 0))
seq = [0]
def send(frames):
    now = int(time.time() * 1e6)
    p = "".join(frames)
    s.sendto(struct.pack("<QQQQQIIII", now, now, now, now, 0, seq[0], len(p), 0, 0) + p,
             ("127.0.0.1", 5015))
    seq[0] += 1
b = socket.create_connection(("127.0.0.1", 5016), 2)
def strings():
    b.send(struct.pack("<II%ds" % len(text), 2002, len(text), text))       # shot string
    for bid, lab in ((4, "A: (unused)"), (5, "B: (unused)")):
        b.send(struct.pack("<IIBBbb%ds" % len(lab), 2001, 4 + len(lab), bid, 0, -1, 1, lab))
t0 = time.time(); k = 0; back = {}
while time.time() - t0 < secs:
    # quad, ArduPilot, disarmed (custom mode flag only), STABILIZE, STANDBY
    f = [v.heartbeat_encode(2, 3, 1, 0, 3, 3).pack(v),
         v.sys_status_encode(0, 0, 0, 0, 0, -1, -1, 0, 0, 0, 0, 0, 0).pack(v),
         v.ekf_status_report_encode(0x3ff, 0, 0, 0, 0, 0).pack(v)]
    send(f)
    if k % 5 == 0:
        strings()
    k += 1
    end = time.time() + 1.0
    while time.time() < end:
        r = select.select([s], [], [], max(0, end - time.time()))[0]
        if r:
            d = s.recv(2048)
            m = mav.MAVLink(None); m.robust_parsing = True
            for msg in m.parse_buffer(d) or []:
                back[msg.get_type()] = back.get(msg.get_type(), 0) + 1
print "sent %d s; MAVLink the STM32 sent back: %r" % (secs, back)
EOF
