#!/bin/sh
# Phase 2 bench test with the STOCK 2.4 GHz card (stand-in until the WLE200NX arrives).
#
# Adds a temporary monitor interface (mon0) on phy0 next to the running SoloLink AP,
# so the SSH link over wlan0-ap stays up. mon0 is pinned to the AP's channel (a phy can
# only be on one channel). Then:
#   1. wfb_rx binds to mon0 and must stay running (pcap open + filter OK),
#   2. wfb_tx injects test packets on mon0 and mon0's tx_packets counter must rise.
# Everything is removed again on exit. Nothing under /etc is touched.
# Test keys are generated in /opt/solo-openipc/keys/test/ (NOT the air-unit keys).
#
# Usage on Artoo:  sh /opt/solo-openipc/test-wfb-mon24.sh
set -u
BIN=/opt/solo-openipc/bin
KEYS=/opt/solo-openipc/keys/test
MON=mon0
PHY=${PHY:-phy0}
LOG=/tmp/wfb-mon24
mkdir -p "$KEYS" "$LOG"

cleanup() {
    [ -n "${TXPID:-}" ] && kill "$TXPID" 2>/dev/null
    [ -n "${RXPID:-}" ] && kill "$RXPID" 2>/dev/null
    [ -n "${GENPID:-}" ] && kill "$GENPID" 2>/dev/null
    ip link set "$MON" down 2>/dev/null
    iw dev "$MON" del 2>/dev/null
}
trap cleanup EXIT INT TERM

echo "== versions"
"$BIN/wfb_rx" -h 2>&1 | grep -i version
# Artoo has no ldd. Static check: an ELF with a PT_INTERP program header (type 3) is dynamic.
for b in wfb_rx wfb_tx wfb_keygen wfb_tx_cmd; do
    python -c 'import struct,sys
d=open(sys.argv[1],"rb").read(4096)
off,=struct.unpack_from("<I",d,28); sz,n=struct.unpack_from("<HH",d,42)
sys.exit(1 if any(struct.unpack_from("<I",d,off+i*sz)[0]==3 for i in range(n)) else 0)' "$BIN/$b" \
        && echo "ok $b is static" || echo "WARN $b is dynamically linked"
done

echo "== test keys"
if [ ! -f "$KEYS/gs.key" ]; then (cd "$KEYS" && "$BIN/wfb_keygen") || { echo "FAIL keygen"; exit 1; }; fi
ls -l "$KEYS"

echo "== monitor interface"
iw dev "$MON" info >/dev/null 2>&1 || iw phy "$PHY" interface add "$MON" type monitor || { echo "FAIL add $MON"; exit 1; }
ip link set "$MON" up || { echo "FAIL $MON up"; exit 1; }
iw dev | grep -A6 "Interface $MON"
iw dev wlan0-ap info | grep channel

echo "== wfb_rx bind"
"$BIN/wfb_rx" -K "$KEYS/gs.key" -p 0 -u 5600 -c 127.0.0.1 -l 1000 "$MON" > "$LOG/rx.log" 2>&1 &
RXPID=$!
sleep 3
if kill -0 "$RXPID" 2>/dev/null; then echo "ok wfb_rx running on $MON"; else echo "FAIL wfb_rx exited:"; cat "$LOG/rx.log"; exit 1; fi

echo "== wfb_tx inject"
TX0=$(cat /sys/class/net/$MON/statistics/tx_packets)
# -Q: go through the qdisc. Without it wfb_tx sets PACKET_QDISC_BYPASS, which needs kernel
# 3.14+; Artoo's 3.10 returns ENOPROTOOPT and wfb_tx exits.
"$BIN/wfb_tx" -Q -K "$KEYS/drone.key" -p 0 -u 5602 -M 1 -B 20 "$MON" > "$LOG/tx.log" 2>&1 &
TXPID=$!
sleep 8   # libsodium may block briefly on the entropy pool at startup (no hw RNG daemon)
# feed 200 x 1000-byte UDP datagrams into wfb_tx's input port (BusyBox nc has no -u; stock Python 2.7 does)
python -c 'import socket,os,time
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
for i in range(200):
    s.sendto(os.urandom(1000),("127.0.0.1",5602)); time.sleep(0.005)'
sleep 2
TX1=$(cat /sys/class/net/$MON/statistics/tx_packets)
if kill -0 "$TXPID" 2>/dev/null; then echo "ok wfb_tx running"; else echo "FAIL wfb_tx exited:"; cat "$LOG/tx.log"; fi
# mac80211 monitor vifs don't count injected frames in tx_packets, so use wfb_tx's own stats.
# PKT line: fec_timeouts:p_incoming:b_incoming:p_injected:b_injected:p_dropped:p_truncated
echo "mon0 tx_packets (not counted on monitor vifs): $TX0 -> $TX1"
awk '$2=="PKT"{split($3,f,":"); inc+=f[2]; inj+=f[4]; drop+=f[6]} END{printf "wfb_tx: incoming=%d injected=%d dropped=%d\n",inc,inj,drop; exit !(inj>0 && drop==0)}' "$LOG/tx.log" \
    && echo "ok injection" || echo "FAIL injection"

echo "== logs"
echo "-- rx"; tail -n 5 "$LOG/rx.log"
echo "-- tx"; tail -n 5 "$LOG/tx.log"
iw dev wlan0-ap info | grep -q type && echo "ok AP still up"
