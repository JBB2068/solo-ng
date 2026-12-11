#!/usr/bin/env python
# Offline check of mav_serial.py's DataflashClient (Python 2.7: run on the controller or the Solo).
#   python test-dataflash-client.py /path/to/mav_serial.py
# Builds REMOTE_LOG_DATA_BLOCK frames like ArduPilot does, checks the START request, the acks
# (CRC, seqno, status) and the file written at seqno * 200.
import imp, os, shutil, struct, sys, tempfile

ms = imp.load_source("mav_serial", sys.argv[1])
tmp = tempfile.mkdtemp()
cfg = dict(ms.DEFAULTS, DATAFLASH_DIR=tmp, DATAFLASH_MIN_FREE_MB="1")
c = ms.DataflashClient(cfg, 1)


def parse_status(fr):
    assert fr[0] == "\xfe" and ord(fr[1]) == 7 and ord(fr[5]) == ms.MSG_LOG_BLOCK_STATUS, repr(fr)
    body = fr[1:6 + 7]
    assert struct.unpack("<H", fr[13:15])[0] == ms.x25(chr(186), ms.x25(body)), "bad crc"
    return struct.unpack("<IBBB", fr[6:13])


def block_frame(seqno, fill, v2=False):
    payload = struct.pack("<IBB", seqno, ms.LOG_SYSID, ms.LOG_COMPID) + fill * 200
    if v2:
        body = struct.pack("<BBBBBB3s", len(payload), 0, 0, 0, 1, 1, "\xb8\0\0") + payload
        return "\xfd" + body + struct.pack("<H", ms.x25(chr(159), ms.x25(body)))
    body = struct.pack("<BBBBB", len(payload), 0, 1, 1, 184) + payload
    return "\xfe" + body + struct.pack("<H", ms.x25(chr(159), ms.x25(body)))


start = c.tick(100.0)
print "start:", parse_status(start)
assert parse_status(start) == (ms.LOG_START, 1, 1, 1)
assert c.tick(100.5) == ""                       # at most one START a second
for i, (seq, fill, v2) in enumerate([(0, "a", False), (2, "c", True), (1, "b", False)]):
    fr = block_frame(seq, fill, v2)
    msgid, sysid, payload, ok = ms.decode(fr)
    assert msgid == 184 and ok, (msgid, ok)
    ack = c.block(payload, 101.0 + i * 0.1)
    print "ack:", parse_status(ack)
    assert parse_status(ack) == (seq, 1, 1, 1)
assert c.tick(102.0) == ""                       # streaming: no START
c.f.flush()
assert c.path.endswith("1.BIN"), c.path
assert open(os.path.join(tmp, "LASTLOG.TXT")).read().strip() == "1"
data = open(c.path, "rb").read()
assert data == "a" * 200 + "b" * 200 + "c" * 200, (len(data), data[:3], data[200:203], data[400:403])
print "file ok:", c.path, len(data)
again = c.tick(110.0)                            # stream stopped: file closed, START again
assert parse_status(again)[0] == ms.LOG_START and c.f is None
# Second stream increments LASTLOG.TXT -> 2.BIN
c.block(ms.decode(block_frame(0, "d", False))[2], 111.0)
c.f.flush()
assert c.path.endswith("2.BIN"), c.path
assert open(os.path.join(tmp, "LASTLOG.TXT")).read().strip() == "2"
c.close("done")
shutil.rmtree(tmp)
print "PASS"
