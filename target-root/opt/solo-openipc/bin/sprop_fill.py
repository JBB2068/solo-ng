#!/usr/bin/env python
# /opt/solo-openipc/bin/sprop_fill.py  (stock Python 2.7 only)
#
# Solo (stock) mode: gets the stock HDMI video going when the Solo forgets to.
# The stock hdmiout decodes nothing until it gets the stream's
# "sprop-parameter-sets" (SPS + PPS) on UDP 5551, which the Solo's vidlaunch
# should send every 200 ms. After a controller restart with the Solo left on,
# it often sends none for many minutes (bench 2026-12-13: video only on the
# Solo-NG picture, hdmiout never opened UDP 5600), although the video itself
# arrives on UDP 5550 with SPS and PPS in it.
#
# While hdmiout waits (nothing bound to UDP 5600), this reads the RTP packets
# arriving on 5550 with a packet socket (the port belongs to app_streamer),
# builds the sprop string from the SPS and PPS in them, the same way gstreamer
# writes it ("base64(SPS),base64(PPS)"), and sends it to 127.0.0.1:5551 once a
# second. Once hdmiout has its pipeline (5600 bound) it only checks every 2 s.
# Started by mode_watch.py in stock mode once a Solo is paired; stopped in Solo-NG mode.
import base64
import socket
import struct
import sys
import time

VID_PORT = 5550      # Solo -> controller RTP (app_streamer)
HDMI_PORT = 5600     # hdmiout binds this once it has a sprop
OOB = ("127.0.0.1", 5551)
ETH_P_IP = 0x0800


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def udp_bound(port):
    want = ":%04X " % port
    try:
        for line in open("/proc/net/udp").readlines()[1:]:
            if want in line.split()[1] + " ":
                return True
    except IOError:
        pass
    return False


def nals(payload):
    """NAL units in one RTP H.264 payload (single NAL or STAP-A)."""
    if not payload:
        return []
    t = ord(payload[0]) & 0x1f
    if 1 <= t <= 23:
        return [payload]
    if t == 24:     # STAP-A
        out, i = [], 1
        while i + 2 <= len(payload):
            n = struct.unpack("!H", payload[i:i + 2])[0]
            out.append(payload[i + 2:i + 2 + n])
            i += 2 + n
        return out
    return []


def rtp_payload(d):
    if len(d) < 12 or (ord(d[0]) >> 6) != 2:
        return None
    i = 12 + 4 * (ord(d[0]) & 0x0f)
    if ord(d[0]) & 0x10 and len(d) >= i + 4:        # header extension
        i += 4 + 4 * struct.unpack("!H", d[i + 2:i + 4])[0]
    if ord(d[0]) & 0x20 and len(d) > i:              # padding
        d = d[:len(d) - ord(d[-1])]
    return d[i:]


def find_sprop(sock, seconds):
    """Read video packets for up to `seconds`; return the sprop string or None."""
    sps = pps = None
    end = time.time() + seconds
    while time.time() < end:
        try:
            d, addr = sock.recvfrom(2048)
        except socket.timeout:
            continue
        if addr[2] == socket.PACKET_OUTGOING or len(d) < 28 or ord(d[9]) != 17:
            continue
        ihl = (ord(d[0]) & 15) * 4
        if struct.unpack("!H", d[ihl + 2:ihl + 4])[0] != VID_PORT:
            continue
        for n in nals(rtp_payload(d[ihl + 8:])):
            t = ord(n[0]) & 0x1f if n else 0
            if t == 7:
                sps = n
            elif t == 8:
                pps = n
        if sps and pps:
            return "%s,%s" % (base64.b64encode(sps), base64.b64encode(pps))
    return None


def main():
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    log("sprop_fill up")
    sent = 0
    while True:
        if udp_bound(HDMI_PORT):
            if sent:
                log("hdmiout is decoding (sent %d sprop)" % sent)
                sent = 0
            time.sleep(2)
            continue
        # cooked packet socket: IP packets without the link header
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(ETH_P_IP))
        sock.settimeout(0.5)
        try:
            while not udp_bound(HDMI_PORT):
                sprop = find_sprop(sock, 3)
                if sprop and len(sprop) < 255:
                    out.sendto(sprop + "\0", OOB)
                    if not sent:
                        log("hdmiout waits: sending sprop %s" % sprop)
                    sent += 1
                    time.sleep(1)
        finally:
            sock.close()


if __name__ == "__main__":
    main()
