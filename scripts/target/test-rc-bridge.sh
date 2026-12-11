#!/bin/sh
# /opt/solo-openipc/test-rc-bridge.sh  - Phase 4 bench test, no radio needed.
#
#   sh /opt/solo-openipc/test-rc-bridge.sh            5 s uplink check + 15 s fake telemetry
#   SECS=60 sh /opt/solo-openipc/test-rc-bridge.sh    feed fake telemetry for 60 s (to look at the screen)
#   KEEP=1 ...                                        leave the bridge running afterwards
#
# 1. start-rc.sh --no-radio (bridge only; nothing goes over the air).
# 2. Listens where wfb_tx would (127.0.0.1:MAV_UPLINK_PORT) and decodes with the
#    stock pymavlink: RC_CHANNELS_OVERRIDE rate/values/CRC, GCS HEARTBEAT.
# 3. Plays a fake vehicle into 127.0.0.1:MAV_DOWNLINK_PORT (v1 frames, v2 frames,
#    a frame split over two datagrams) and checks the bridge's v2->v1 conversion.
#    The stock screen should leave "Waiting for Solo" and show battery/GPS/alt.

BASE=/opt/solo-openipc
. $BASE/etc/openipc.conf
SECS=${SECS:-15}

$BASE/start-rc.sh --no-radio
sleep 2
tail -n 3 $LOG_DIR/rc_bridge.log

python - $MAV_UPLINK_PORT $MAV_DOWNLINK_PORT $SECS <<'EOF'
import socket, struct, sys, time
sys.path.insert(0, "/opt/solo-openipc/bin")
import rc_bridge
from pymavlink.dialects.v10 import ardupilotmega as mav

up_port, down_port, secs = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])

# ---- uplink check
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("127.0.0.1", up_port))
s.settimeout(0.5)
m = mav.MAVLink(None)
m.robust_parsing = True
counts = {}
last = None
t0 = time.time()
while time.time() - t0 < 5.0:
    try:
        d = s.recv(4096)
    except socket.timeout:
        continue
    for msg in m.parse_buffer(d) or []:
        t = msg.get_type()
        counts[t] = counts.get(t, 0) + 1
        if t == "RC_CHANNELS_OVERRIDE":
            last = msg
        if t == "HEARTBEAT":
            hb = msg
el = time.time() - t0
print "UPLINK %.1fs: %r" % (el, counts)
print "UPLINK crc errors: %d" % m.total_receive_errors
if last:
    print "UPLINK RC_CHANNELS_OVERRIDE from sys %d comp %d -> target %d/%d, %.1f Hz" % (
        last.get_srcSystem(), last.get_srcComponent(), last.target_system,
        last.target_component, counts["RC_CHANNELS_OVERRIDE"] / el)
    print "UPLINK channels: %r" % ([last.chan1_raw, last.chan2_raw, last.chan3_raw,
        last.chan4_raw, last.chan5_raw, last.chan6_raw, last.chan7_raw, last.chan8_raw],)
s.close()

# ---- v2 -> v1 conversion (offline)
def v2frame(msgid, payload, crc_extra, sysid=1, compid=1, seq=0):
    while payload and payload[-1] == "\0":
        payload = payload[:-1]          # v2 zero-trimming
    hdr = struct.pack("<BBBBBB", len(payload), 0, 0, seq, sysid, compid) + \
          struct.pack("<I", msgid)[:3]
    crc = rc_bridge.x25crc(hdr + payload + chr(crc_extra))
    return "\xfd" + hdr + payload + struct.pack("<H", crc)

table = rc_bridge.build_v1_table()
print "V1 table entries: %d" % len(table)
sysst = mav.MAVLink_sys_status_message(0, 0, 0, 500, 16200, 1230, 80, 0, 0, 0, 0, 0, 0)
v2 = v2frame(1, sysst.pack(mav.MAVLink(None, 1, 1))[6:-2], table[1][0])
st = rc_bridge.MavStream(table)
out = st.feed(v2[:7]) + st.feed(v2[7:])
chk = mav.MAVLink(None)
msgs = chk.parse_buffer("".join(out)) or []
print "V2->V1: in %d bytes, out %r, decoded %r, crc errors %d" % (
    len(v2), [len(f) for f in out], [(x.get_type(), getattr(x, "voltage_battery", None),
    getattr(x, "battery_remaining", None)) for x in msgs], chk.total_receive_errors)

# ---- fake vehicle into the downlink port
v = mav.MAVLink(None, 1, 1)
d = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
dst = ("127.0.0.1", down_port)
print "FAKE VEHICLE: sending telemetry for %d s" % secs
t0 = time.time(); n = 0
while time.time() - t0 < secs:
    k = int(time.time() - t0)
    # quad, ArduPilot, LOITER, ACTIVE; "armed" (0x80) for the second half so the
    # STM32 moves from the arming screen to the flight telemetry screen
    armed = 128 if time.time() - t0 > secs / 2 else 0
    hb = v.heartbeat_encode(2, 3, 81 | armed, 5, 4, 3).pack(v)
    if n % 2:
        # same heartbeat as v2, split over two datagrams
        f = v2frame(0, hb[6:-2], 50, seq=n & 0xff)
        d.sendto(f[:5], dst); d.sendto(f[5:], dst)
    else:
        d.sendto(hb, dst)
    pkt = v.sys_status_encode(0, 0, 0, 500, 16200 - 10 * k, 1230, 80 - k / 4, 0, 0, 0, 0, 0, 0).pack(v)
    pkt += v.gps_raw_int_encode(0, 3, 373000000, -1220000000, 50000, 120, 150, 0, 0, 12).pack(v)
    pkt += v.global_position_int_encode(0, 373000000, -1220000000, 62300, 12300 + 100 * k, 0, 0, 0, 0).pack(v)
    pkt += v.vfr_hud_encode(0.0, 0.0, 0, 50, 12.3 + 0.1 * k, 0.0).pack(v)
    # all EKF flags good, so the STM32 stops waiting for EKF/GPS
    pkt += v.ekf_status_report_encode(flags=0x3ff, velocity_variance=0.1,
        pos_horiz_variance=0.1, pos_vert_variance=0.1, compass_variance=0.1,
        terrain_alt_variance=0.0).pack(v)
    d.sendto(pkt, dst)
    n += 1
    time.sleep(0.5)
print "FAKE VEHICLE: done (%d rounds)" % n
EOF

sleep 1
echo "--- bridge status"
cat /var/run/solo-openipc-rc.status
echo "--- button clicks seen during this run (Fly/A/B/Pause/RTL pick mode slots)"
tail -n 50 $LOG_DIR/rc_bridge.log | grep 'mode slot'
grep -i -e error -e Traceback $LOG_DIR/rc_bridge.log | tail -n 5
if [ "${KEEP:-0}" = 1 ]; then
    echo "bridge left running (stop with $BASE/stop-rc.sh)"
else
    $BASE/stop-rc.sh
    echo "--- after stop: DNAT rules / solo.ip"
    iptables -t nat -S OUTPUT
    ls -l /var/run/solo.ip 2>&1
fi
