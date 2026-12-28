#!/usr/bin/env python
# /opt/solo-openipc/bin/calib.py  (stock Python 2.7 on the controller; also runs under Python 3)
#
# ArduPilot sensor calibration over MAVLink, for the HDMI menu (bin/menu.py, page
# "Calibration") and the phone page (web/settings_server.py -> menu.py on CAL_PORT).
# See docs/calibration.md.
#
#   level   MAV_CMD_PREFLIGHT_CALIBRATION (241), param5 = 2: level the horizon (trim).
#           One COMMAND_ACK says if it worked.
#   accel   MAV_CMD_PREFLIGHT_CALIBRATION (241), param5 = 1: the 6-side IMU calibration.
#           The autopilot asks for each side with COMMAND_LONG MAV_CMD_ACCELCAL_VEHICLE_POS
#           (42429, param1 = 1 level, 2 left, 3 right, 4 nose down, 5 nose up, 6 back) and a
#           STATUSTEXT "Place vehicle ... and press any key."; we answer with the same command
#           and the same position (ArduPilot 3.5+), or COMMAND_ACK (0, 1) where the vehicle
#           doesn't know that command. The end: param1 16777215 = success, 16777216 = failed.
#   mag     MAV_CMD_DO_START_MAG_CAL (42424): all compasses, retry off, autosave on.
#           MAG_CAL_PROGRESS (191) per compass while it runs, MAG_CAL_REPORT (192) at the end.
#           Cancel: MAV_CMD_DO_CANCEL_MAG_CAL (42426). New offsets need a reboot.
#   After a level, accel or mag that worked the autopilot is restarted (Jon, 2026-12-17).
#   reboot  MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN (246), param1 = 1 (autopilot only).
#
# Commands go up as MAVLink v1 (every link here passes v1). Nothing starts while the
# vehicle is armed or not heard; the stick link is never touched.

import struct

CMD_PREFLIGHT_CAL = 241
CMD_REBOOT = 246
CMD_START_MAG = 42424
CMD_CANCEL_MAG = 42426
CMD_ACCEL_POS = 42429
POS_SUCCESS, POS_FAILED = 16777215, 16777216

SIDES = {1: "level", 2: "on its LEFT side", 3: "on its RIGHT side",
         4: "nose DOWN", 5: "nose UP", 6: "on its BACK (upside down)"}
# STATUSTEXT fallback ("Place vehicle on its LEFT side and press any key.")
SIDE_WORDS = [(6, "BACK"), (2, "LEFT"), (3, "RIGHT"), (4, "nose DOWN"), (5, "nose UP"), (1, "level")]
MAG_STATUS = {0: "not started", 1: "waiting", 2: "step 1", 3: "step 2", 4: "done", 5: "failed",
              6: "bad orientation", 7: "bad radius"}
MAV_RESULT = {0: "accepted", 1: "temporarily rejected", 2: "denied", 3: "unsupported",
              4: "failed", 5: "in progress", 6: "cancelled"}

TRIES = 3            # command resends
RESEND_S = 1.5
HEARD_S = 3.0        # HEARTBEAT this recent = vehicle present
RESTART_S = 2.0      # success -> restart: the new values are written first
RESTART_MAX_S = 40.0 # the autopilot is back by then (a Cube: about 10 s)
MAG_QUIET_S = 15.0   # no MAG_CAL_* this long while running = lost


def x25(data, crc=0xFFFF):
    for b in bytearray(data):
        t = b ^ (crc & 0xFF)
        t = (t ^ (t << 4)) & 0xFF
        crc = ((crc >> 8) ^ (t << 8) ^ (t << 3) ^ (t >> 4)) & 0xFFFF
    return crc


def ctext(b):
    s = b.split(b"\0")[0]
    return s.decode("ascii", "replace") if isinstance(s, bytes) else s


class Calib(object):
    """State of one calibration. send(frame) puts a MAVLink v1 frame on the uplink.
    Feed every downlink frame to on_frame() and call tick() often."""

    def __init__(self, send, sysid=255, compid=190, tsys=1, tcomp=1):
        self.send, self.sysid, self.compid, self.tsys, self.tcomp = send, sysid, compid, tsys, tcomp
        self.seq = 0
        self.armed = None        # from HEARTBEAT
        self.heard_t = 0.0
        self.kind = None         # "level" / "accel" / "mag" / "reboot"
        self.state = "idle"      # idle, starting, side, sampling, running, restarting, done, failed
        self.result = ""         # what worked, while the autopilot restarts
        self.restart_t = 0.0     # send the restart then (0: sent)
        self.sent_t = 0.0        # when it was sent
        self.msg = ""            # what to show
        self.step = 0            # accel side asked for
        self.next_t = 0.0        # when "next" was sent
        self.use_ack = False     # old firmware: confirm sides with COMMAND_ACK
        self.mag = {}            # compass id -> [pct, status, fitness or None]
        self.mag_mask = 0
        self.last_t = 0.0        # last calibration message from the vehicle
        self.pending = None      # [cmd, params, tries, resend_at] until COMMAND_ACK
        self.text = ""           # last STATUSTEXT (shown while calibrating)
        self.changed = False

    # -- MAVLink out
    def frame(self, msgid, extra, payload):
        hdr = struct.pack("<BBBBB", len(payload), self.seq, self.sysid, self.compid, msgid)
        self.seq = (self.seq + 1) & 0xFF
        return b"\xfe" + hdr + payload + struct.pack("<H", x25(bytearray([extra]), x25(hdr + payload)))

    def command(self, cmd, params, now, retry=True):
        p = (list(params) + [0.0] * 7)[:7]
        self.send(self.frame(76, 152, struct.pack("<7fHBBB", *(p + [cmd, self.tsys, self.tcomp, 0]))))
        self.pending = [cmd, p, 1, now + RESEND_S] if retry else None

    def ack(self, command, result):
        self.send(self.frame(77, 143, struct.pack("<HB", command, result)))

    # -- state
    def present(self, now):
        return self.heard_t and now - self.heard_t < HEARD_S

    def busy(self):
        return self.measuring() or self.state == "restarting"

    def measuring(self):
        return self.state in ("starting", "side", "sampling", "running")

    def worked(self, result, now):
        """A calibration worked: restart the autopilot so that it uses it."""
        self.pending = None
        self.result, self.restart_t, self.sent_t = result, now + RESTART_S, 0.0
        self.set("restarting", "%s. Restarting the autopilot..." % result)

    def restarting(self, now):
        """The restart command is out: wait for the autopilot to go quiet and come back."""
        self.restart_t, self.sent_t = 0.0, now
        self.set("restarting", "%sRestarting the autopilot..." % (self.result + ". " if self.result else ""))

    def restarted(self, text):
        self.pending, self.restart_t = None, 0.0
        self.set("done", (self.result + ". " if self.result else "") + text)

    def set(self, state, msg, now=None):
        self.state, self.msg = state, msg
        self.changed = True

    def start(self, kind, now):
        """Start level / accel / mag / reboot. Returns an error text, or None."""
        if kind not in ("level", "accel", "mag", "reboot"):
            return "unknown calibration %s" % kind
        if not self.present(now):
            return "no vehicle heard"
        if self.armed:
            return "vehicle is armed: disarm first"
        if self.busy():
            return "a calibration is running: cancel it first"
        self.kind, self.step, self.use_ack, self.text = kind, 0, False, ""
        self.mag, self.mag_mask, self.last_t, self.result = {}, 0, now, ""
        if kind == "level":
            self.set("starting", "Levelling: keep the vehicle still and flat")
            self.command(CMD_PREFLIGHT_CAL, [0, 0, 0, 0, 2], now)
            self.pending[3] = now + 5.0      # the ACK comes after the levelling itself
        elif kind == "accel":
            self.set("starting", "Starting IMU calibration...")
            self.command(CMD_PREFLIGHT_CAL, [0, 0, 0, 0, 1], now)
        elif kind == "mag":
            self.set("starting", "Starting compass calibration...")
            # all compasses, no retry, autosave, no delay, no autoreboot
            self.command(CMD_START_MAG, [0, 0, 1, 0, 0], now)
        else:
            self.set("starting", "Rebooting the autopilot...")
            self.command(CMD_REBOOT, [1], now)
        return None

    def next(self, now):
        """Accel: the vehicle is on the side asked for."""
        if self.kind != "accel" or self.state != "side":
            return "nothing to confirm"
        if self.use_ack:
            self.ack(0, 1)
        else:
            self.command(CMD_ACCEL_POS, [self.step], now, retry=False)
        self.next_t = now
        self.set("sampling", "Hold still: measuring %s..." % SIDES.get(self.step, "side %d" % self.step))
        return None

    def cancel(self, now):
        if not self.busy():
            return "nothing running"
        if self.state == "restarting":
            return "the autopilot is restarting"
        if self.kind == "mag":
            self.command(CMD_CANCEL_MAG, [0], now, retry=False)
        # ArduPilot has no accel-cal cancel; it ends itself, or at the next reboot.
        self.pending = None
        self.set("failed", "Cancelled" + (" (the IMU calibration ends at the next reboot)"
                                          if self.kind == "accel" else ""))
        return None

    def do(self, action, now):
        if action == "next":
            return self.next(now)
        if action == "cancel":
            return self.cancel(now)
        return self.start(action, now)

    # -- MAVLink in
    def on_frame(self, msgid, sysid, compid, p, now):
        if sysid != self.tsys:
            return
        if msgid == 0 and compid == 1 and len(p) >= 7:            # HEARTBEAT
            armed = bool(bytearray(p[6:7])[0] & 128)
            if armed != self.armed:
                self.changed = True
            gap, self.armed, self.heard_t = now - self.heard_t, armed, now
            if self.state == "restarting":
                if armed:
                    self.restarted("Not restarted: the vehicle armed")
                elif self.sent_t and gap > HEARD_S:
                    self.restarted("The autopilot has restarted")
            elif armed and self.busy():
                self.pending = None
                self.set("failed", "Stopped: the vehicle armed")
        elif msgid == 77 and len(p) >= 3:                          # COMMAND_ACK
            cmd, res = struct.unpack("<HB", p[:3])
            self.on_ack(cmd, res, now)
        elif msgid == 76 and len(p) >= 33:                         # COMMAND_LONG to us
            p1 = struct.unpack("<f", p[:4])[0]
            cmd = struct.unpack("<H", p[28:30])[0]
            if cmd == CMD_ACCEL_POS and self.kind == "accel":
                self.on_side(int(round(p1)), now)
        elif msgid == 253 and len(p) >= 2:                         # STATUSTEXT
            t = ctext(p[1:51])
            if self.busy() or (self.kind and now - self.last_t < 10):
                self.text = t
                self.changed = True
            if self.kind == "accel" and self.measuring():
                if t.startswith("Place vehicle"):
                    for n, w in SIDE_WORDS:
                        if w in t:
                            self.on_side(n, now)
                            break
                elif "Calibration successful" in t:
                    self.on_side(POS_SUCCESS, now)
                elif "Calibration FAILED" in t or "Calibration cancelled" in t:
                    self.on_side(POS_FAILED, now)
        elif msgid == 191 and len(p) >= 17 and self.kind == "mag":  # MAG_CAL_PROGRESS
            cid, mask, st, attempt, pct = struct.unpack("<5B", p[12:17])
            self.pending = None
            self.last_t = now
            self.mag_mask |= mask | (1 << cid)
            old = self.mag.get(cid, [0, 0, None])
            self.mag[cid] = [pct, st, old[2]]
            if self.state in ("starting", "running"):
                self.set("running", "Rotate the vehicle: point each side down in turn")
            self.changed = True
        elif msgid == 192 and len(p) >= 44 and self.kind == "mag":  # MAG_CAL_REPORT
            fitness = struct.unpack("<f", p[:4])[0]
            cid, mask, st, saved = struct.unpack("<4B", p[40:44])
            self.pending = None
            self.last_t = now
            self.mag_mask |= mask | (1 << cid)
            self.mag[cid] = [100 if st == 4 else self.mag.get(cid, [0])[0], st, fitness]
            self.changed = True
            ids = [i for i in range(8) if self.mag_mask & (1 << i)]
            if self.measuring() and all(self.mag.get(i, [0, 0, None])[2] is not None for i in ids):
                bad = [i for i in ids if self.mag[i][1] != 4]
                if bad:
                    self.set("failed", "Compass %s failed (%s): try again away from metal" % (
                        " ".join(str(i + 1) for i in bad), MAG_STATUS.get(self.mag[bad[0]][1], "?")))
                else:
                    self.worked("Compass calibrated", now)

    def on_ack(self, cmd, res, now):
        if self.pending is not None and cmd == self.pending[0]:
            self.pending = None
        if cmd == CMD_ACCEL_POS and self.kind == "accel" and res != 0 and self.state == "sampling":
            # firmware without MAV_CMD_ACCELCAL_VEHICLE_POS: the old "press any key" ack
            self.use_ack = True
            self.ack(0, 1)
            return
        what = MAV_RESULT.get(res, "result %d" % res)
        if self.state == "restarting" and cmd == CMD_REBOOT and res != 0:
            self.restarted("Restart %s: switch the vehicle off and on" % what)
        if not self.measuring():
            return
        if cmd == CMD_PREFLIGHT_CAL and self.kind == "level":
            if res == 0:
                self.worked("Level saved", now)
            else:
                self.set("failed", "Level %s: keep it still and flat, disarmed" % what)
        elif cmd == CMD_PREFLIGHT_CAL and self.kind == "accel":
            if res not in (0, 5):
                self.set("failed", "IMU calibration %s" % what)
            elif self.state == "starting":
                self.set("starting", "Waiting for the vehicle...")
        elif cmd == CMD_START_MAG and self.kind == "mag":
            if res not in (0, 5):
                self.set("failed", "Compass calibration %s" % what)
            elif self.state == "starting":
                self.set("running", "Rotate the vehicle: point each side down in turn")
        elif cmd == CMD_REBOOT and self.kind == "reboot":
            if res == 0:
                self.restarting(now)
            else:
                self.set("failed", "Reboot %s" % what)

    def on_side(self, pos, now):
        self.last_t = now
        if not self.measuring():
            return                # already over: success comes both as a command and as a text
        if pos == POS_SUCCESS:
            self.worked("IMU calibrated", now)
        elif pos == POS_FAILED:
            self.pending = None
            self.set("failed", "IMU calibration failed: keep each side still, try again")
        elif pos in SIDES:
            self.pending = None
            if self.state == "sampling" and pos == self.step and now - self.next_t < 2.5:
                return            # the same request again before our answer got there
            if self.state == "side" and pos == self.step:
                return            # the autopilot repeats it every few seconds
            self.step = pos
            self.set("side", "Place the vehicle %s, then confirm (%d of 6)" % (SIDES[pos], pos))

    def tick(self, now):
        if self.pending is not None and now >= self.pending[3]:
            cmd, params, tries = self.pending[:3]
            if tries >= TRIES:
                self.pending = None
                if self.busy() and self.state == "starting":
                    self.set("failed", "The vehicle didn't answer")
                elif self.kind == "reboot" and self.busy():
                    self.restarting(now)
            else:
                self.send(self.frame(76, 152, struct.pack("<7fHBBB", *(params + [cmd, self.tsys, self.tcomp, tries]))))
                self.pending = [cmd, params, tries + 1, now + RESEND_S]
        if self.kind == "mag" and self.state == "running" and now - self.last_t > MAG_QUIET_S:
            self.set("failed", "Lost contact with the compass calibration")
        if self.state == "restarting":
            if self.restart_t and now >= self.restart_t:
                self.restarting(now)
                self.command(CMD_REBOOT, [1], now)
            elif self.sent_t and now - self.sent_t > RESTART_MAX_S:
                if self.present(now):
                    self.restarted("No restart seen: switch the vehicle off and on")
                else:
                    self.pending = None
                    self.set("failed", "The autopilot has not come back: switch the vehicle off and on")
        if self.measuring() and self.heard_t and now - self.heard_t > 10:
            self.pending = None
            self.set("failed", "Lost the vehicle")

    # -- views
    def mag_lines(self):
        out = []
        for cid in sorted(self.mag):
            pct, st, fit = self.mag[cid]
            s = "%d %%" % pct if fit is None else MAG_STATUS.get(st, "?")
            if fit is not None:
                s += " (fitness %.1f)" % fit
            out.append(("Compass %d" % (cid + 1), s))
        return out

    def view(self, now):
        """JSON for the phone page."""
        return {"present": bool(self.present(now)), "armed": bool(self.armed), "kind": self.kind,
                "state": self.state, "busy": self.busy(), "msg": self.msg, "step": self.step,
                "text": self.text, "compass": [{"name": n, "value": v} for n, v in self.mag_lines()]}
