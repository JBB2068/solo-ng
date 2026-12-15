#!/usr/bin/env python3
"""Bench test for rc_lock on the PC: fake wfb_rx (uplink), mavfwd and the FC heartbeat.

    make test        (or: python3 test_rc_lock.py ./rc_lock)

Uses ports 24550-24553 so it can run next to anything else.
"""
import socket
import struct
import subprocess
import sys
import tempfile
import time
import os

UP_IN, UP_OUT, DOWN_IN, DOWN_OUT = 24550, 24549, 24553, 24551


def v1(msgid, sys_, comp, payload, seq=0):
    return struct.pack("<BBBBBB", 0xFE, len(payload), seq, sys_, comp, msgid) + payload + b"\0\0"


def v2(msgid, sys_, comp, payload, seq=0):
    return (struct.pack("<BBBBBBB", 0xFD, len(payload), 0, 0, seq, sys_, comp)
            + struct.pack("<I", msgid)[:3] + payload + b"\0\0")


def override(sys_, comp):
    return v1(70, sys_, comp, struct.pack("<8HBB", *([1500] * 8 + [1, 1])))


def heartbeat(armed, sys_=1, comp=1):
    base = 0x80 if armed else 0
    p = struct.pack("<IBBBBB", 5, 2, 3, base | 0x01, 4, 3)
    return v2(0, sys_, comp, p)


def main():
    exe = sys.argv[1] if len(sys.argv) > 1 else "./rc_lock"
    status = tempfile.mktemp()
    proc = subprocess.Popen([exe, "-u", str(UP_IN), "-U", str(UP_OUT), "-d", str(DOWN_IN),
                             "-D", str(DOWN_OUT), "-h", "300", "-s", status])
    time.sleep(0.3)
    mavfwd_in = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    mavfwd_in.bind(("127.0.0.1", UP_OUT))
    mavfwd_in.settimeout(0.2)
    wfbtx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    wfbtx.bind(("127.0.0.1", DOWN_OUT))
    wfbtx.settimeout(0.2)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def up(data):
        tx.sendto(data, ("127.0.0.1", UP_IN))
        try:
            return mavfwd_in.recv(4096)
        except socket.timeout:
            return b""

    def down(data):
        tx.sendto(data, ("127.0.0.1", DOWN_IN))
        got = wfbtx.recv(4096)
        assert got == data, "downlink must pass untouched"
        time.sleep(0.02)

    fails = 0

    def check(name, cond):
        nonlocal fails
        print(("ok   " if cond else "FAIL ") + name)
        fails += 0 if cond else 1

    try:
        A, B = (255, 210), (255, 231)
        hb = v1(0, 255, 210, struct.pack("<IBBBBB", 0, 6, 8, 0, 0, 3))
        check("A takes the free lock", up(override(*A)) == override(*A))
        check("B dropped while A holds (state unknown = armed)", up(override(*B)) == b"")
        check("B's other messages still pass", up(hb) == hb)
        mixed = override(*B) + hb
        check("mixed datagram: only B's sticks removed", up(mixed) == hb)
        check("garbage passes untouched", up(b"\x01\x02\x03") == b"\x01\x02\x03")
        down(heartbeat(True))
        time.sleep(0.5)
        check("armed: B still dropped after A goes quiet", up(override(*B)) == b"")
        check("armed: A comes back and is accepted", up(override(*A)) == override(*A))
        # a heartbeat split over two datagrams
        h = heartbeat(False)
        down(h[:7])
        down(h[7:])
        check("disarm releases: B takes the lock", up(override(*B)) == override(*B))
        check("then A is dropped", up(override(*A)) == b"")
        time.sleep(0.5)
        check("disarmed + holder silent: A takes over", up(override(*A)) == override(*A))
        down(heartbeat(True))
        check("GCS heartbeat does not change armed state",
              (down(v1(0, 255, 190, struct.pack("<IBBBBB", 0, 6, 8, 0, 0, 3))) or True))
        time.sleep(0.5)
        check("armed again: B dropped even after A silent", up(override(*B)) == b"")
        st = open(status).read()
        print(st)
        check("status file", "armed=1" in st and "lock=255/210" in st)
    finally:
        proc.terminate()
        proc.wait()
        if os.path.exists(status):
            os.unlink(status)
    print("%d failed" % fails)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
