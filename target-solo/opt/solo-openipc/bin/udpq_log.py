#!/usr/bin/env python
# udpq_log.py PORT [INTERVAL_S]
# Logs how full the UDP receive queue of 127.0.0.1:PORT is (wfb_tx-video's video
# input, filled by GStreamer, drained by injection). One line per second:
#   time max_bytes avg_bytes drops
# max/avg are the kernel's rx_queue (bytes incl. overhead) sampled every
# INTERVAL_S; drops is the socket's drop counter (/proc/net/udp last field).
# Read-only: it touches nothing but /proc/net/udp. Python 2.7 (stock Solo).
import sys
import time

def sample(hexport):
    with open("/proc/net/udp") as f:
        f.readline()
        for line in f:
            p = line.split()
            if p[1].endswith(":" + hexport):
                return int(p[4].split(":")[1], 16), int(p[-1])
    return None

def main():
    port = int(sys.argv[1])
    step = float(sys.argv[2]) if len(sys.argv) > 2 else 0.05
    hexport = "%04X" % port
    t_end = time.time() + 1.0
    mx = tot = n = 0
    drops = None
    while True:
        s = sample(hexport)
        if s:
            q, drops = s
            mx = max(mx, q)
            tot += q
            n += 1
        now = time.time()
        if now >= t_end:
            if n:
                sys.stdout.write("%s %d %d %s\n" % (time.strftime("%H:%M:%S"), mx, tot // n, drops))
            else:
                sys.stdout.write("%s no socket on port %d\n" % (time.strftime("%H:%M:%S"), port))
            sys.stdout.flush()
            t_end = now + 1.0
            mx = tot = n = 0
        time.sleep(step)

if __name__ == "__main__":
    main()
