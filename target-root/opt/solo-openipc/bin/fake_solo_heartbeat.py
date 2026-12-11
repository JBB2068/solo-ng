#!/usr/bin/env python
# Bench helper: keep the Artoo STM32 from idle-powering-off when no Solo is paired.
#
# Artoo's STM32 firmware stops its 10-minute idle countdown while
# FlightManager::linkIsConnected() is true. That is driven by MAVLink arriving
# from "the vehicle": a HEARTBEAT connects the link, and silence for ~3 s drops it.
# The i.MX6 'stm32' daemon forwards MAVLink it receives on UDP 127.0.0.1:<mavDestPort>
# (5015 in /etc/sololink.conf) to the STM32 over /dev/ttymxc1.
#
# This script sends a MAVLink v1 HEARTBEAT to that port once per second.
# It changes no files. Stop it (kill / Ctrl-C) and the normal timeout returns.
#
# Python 2.7, stdlib only.
import socket
import struct
import sys
import time

HOST = "127.0.0.1"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 5015

SYSID = 1          # look like a vehicle autopilot
COMPID = 1
MSGID_HEARTBEAT = 0
CRC_EXTRA_HEARTBEAT = 50

MAV_TYPE_QUADROTOR = 2
MAV_AUTOPILOT_ARDUPILOTMEGA = 3
MAV_STATE_STANDBY = 3


def x25_crc(data, crc=0xFFFF):
    for ch in data:
        b = ord(ch) ^ (crc & 0xFF)
        b = (b ^ (b << 4)) & 0xFF
        crc = ((crc >> 8) ^ (b << 8) ^ (b << 3) ^ (b >> 4)) & 0xFFFF
    return crc


def heartbeat(seq):
    # custom_mode u32, type u8, autopilot u8, base_mode u8, system_status u8, mavlink_version u8
    payload = struct.pack("<IBBBBB", 0, MAV_TYPE_QUADROTOR, MAV_AUTOPILOT_ARDUPILOTMEGA,
                          0, MAV_STATE_STANDBY, 3)
    header = struct.pack("<BBBBB", len(payload), seq & 0xFF, SYSID, COMPID, MSGID_HEARTBEAT)
    crc = x25_crc(header + payload)
    crc = x25_crc(chr(CRC_EXTRA_HEARTBEAT), crc)
    return "\xfe" + header + payload + struct.pack("<H", crc)


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    seq = 0
    sys.stdout.write("fake_solo_heartbeat: sending HEARTBEAT to %s:%d at 1 Hz\n" % (HOST, PORT))
    sys.stdout.flush()
    while True:
        try:
            sock.sendto(heartbeat(seq), (HOST, PORT))
        except socket.error as e:
            sys.stderr.write("send failed: %s\n" % e)
        seq += 1
        time.sleep(1.0)


if __name__ == "__main__":
    main()
