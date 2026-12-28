# -*- coding: utf-8 -*-
"""
Restore every ArduPilot parameter on the Solo's Cube to its firmware defaults
(Firmware tab, "Restore All Default Parameters"). Python 2.7 (the Solo) and 3.

Same routine as param-reset/solo_param_reset.py, run as a job thread inside the web app:
  1. connect (calib_mgr endpoints) and refuse while the vehicle is ARMED,
  2. download every parameter and save a backup (.param, "NAME VALUE" lines),
  3. MAV_CMD_PREFLIGHT_STORAGE param1=2 (reset all parameters; what Mission Planner and
     QGC send) and reboot the Cube,
  4. put back the Solo-essential link settings (SERIAL1 MAVLink at 921600, MAV_SYSID 1;
     MAVLink 2 on Open Solo 4.1.0 or newer, MAVLink 1 on older ones) where they differ,
     rebooting again only if one had to be written,
  5. read them back and report.

After the reset ALL tuning, accel/level/compass calibration, failsafes and the
gimbal/camera setup are firmware defaults. On CubeSolo/CubeGreen-solo the firmware
defaults (hwdef defaults.parm plus the parameters embedded in the .apj) already hold the
Solo frame, motor, battery and SERIAL1 settings. Recalibrate accel, level and compass
before flying.

Not Open Solo's /firmware/resetParams flag: before 4.1.0 that sets SYSID_SW_MREV, which
ArduCopter 4.x no longer has, so it does nothing.
"""

import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import calib_mgr          # noqa: E402  (connection, reboot, single param read/write)
import version_mgr        # noqa: E402  (which MAVLink version this Open Solo needs)
try:
    import param_mgr      # noqa: E402  (full parameter download for the backup)
except Exception:         # pragma: no cover
    param_mgr = None

MAV_CMD_PREFLIGHT_STORAGE = 245
PARAM_RESET_ALL = 2               # param1: reset all parameters to defaults
MAV_RESULT_ACCEPTED = 0
MAV_MODE_FLAG_SAFETY_ARMED = 128

# What the Solo's companion computer and controller need to see the Cube:
# MAVLink on SERIAL1 at 921600 from system 1.
SOLO_ESSENTIALS = [
    # 2 (MAVLink 2) from Open Solo 4.1.0; 1 before (the older stm32 bridge only passes 0xFE frames)
    ("SERIAL1_PROTOCOL", version_mgr.solo_mavlink_protocol()),
    ("SERIAL1_BAUD", 921),     # /etc/sololink.conf telemBaud=921600
    ("MAV_SYSID", 1),          # 4.7+ name of SYSID_THISMAV
]
# Older firmware (before 4.7) calls MAV_SYSID this
SOLO_ESSENTIAL_ALIASES = {"MAV_SYSID": "SYSID_THISMAV"}

CONFIRM_WORD = "RESET"


def backup_dir():
    """Where backups go: /log on the Solo (the app folder may be on the read-only rootfs)."""
    if calib_mgr.is_on_solo():
        return "/log/param_backups"
    return os.path.join(ROOT, "backups")


def _fmt(v):
    v = float(v)
    if v == int(v) and abs(v) < 1e9:
        return str(int(v))
    return "%.9g" % v


def _same(a, b):
    a = float(a)
    b = float(b)
    return a == b or abs(a - b) <= max(1e-6, 1e-5 * max(abs(a), abs(b)))


def save_param_file(path, params, header):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    with open(path, "w") as f:
        f.write("# %s\n" % header)
        for k in sorted(params):
            f.write("%s %s\n" % (k, _fmt(params[k])))


class ParamResetJob(object):
    """One reset at a time. State is read by /api/params/reset-defaults/status."""

    def __init__(self):
        self.lock = threading.RLock()
        self.running = False
        self.status = "ready"       # ready | running | done | error
        self.stage = ""
        self.progress = 0
        self.message = "Ready."
        self.logs = []
        self.backup_file = None
        self.backup_count = 0
        self.finished_at = None
        # injectable for tests
        self.connect_fn = calib_mgr.get_mavlink_connection
        self.reboot_fn = calib_mgr.reboot_autopilot
        self.read_fn = calib_mgr.read_param
        self.write_fn = calib_mgr.set_param
        self.fetch_fn = (param_mgr.fetch_all_params if param_mgr is not None else None)
        self.settle_secs = 3.0
        self.ack_timeout = 5.0

    # ------------------------------------------------------------------ state
    def log(self, msg, level="INFO"):
        entry = {"time": time.strftime("%H:%M:%S"), "level": level, "message": msg}
        with self.lock:
            self.logs.append(entry)
            if len(self.logs) > 300:
                self.logs = self.logs[-300:]
        print("[%s] [PARAM_RESET] %s" % (entry["time"], msg))

    def _set(self, stage=None, progress=None, message=None):
        with self.lock:
            if stage is not None:
                self.stage = stage
            if progress is not None:
                self.progress = int(progress)
            if message is not None:
                self.message = message

    def get_status(self):
        with self.lock:
            return {
                "running": self.running,
                "status": self.status,
                "stage": self.stage,
                "progress": self.progress,
                "message": self.message,
                "backup_file": os.path.basename(self.backup_file) if self.backup_file else None,
                "backup_count": self.backup_count,
                "logs": list(self.logs),
            }

    def is_running(self):
        with self.lock:
            return self.running

    # ------------------------------------------------------------------ start
    def start(self, confirm=None, endpoint=None, wait=False):
        """Start the reset. confirm must be "RESET" (the page asks the user to type it)."""
        if (confirm or "").strip().upper() != CONFIRM_WORD:
            return False, "Not confirmed: type %s to restore all default parameters." % CONFIRM_WORD
        with self.lock:
            if self.running:
                return False, "A parameter reset is already running."
            self.running = True
            self.status = "running"
            self.stage = "connect"
            self.progress = 0
            self.message = "Connecting to the Cube..."
            self.logs = []
            self.backup_file = None
            self.backup_count = 0
            self.finished_at = None
        t = threading.Thread(target=self._worker, args=(endpoint,))
        t.daemon = True
        t.start()
        if wait:
            t.join()
        return True, "Restoring all default parameters on the Cube."

    def _finish(self, ok, message):
        with self.lock:
            self.running = False
            self.status = "done" if ok else "error"
            self.message = message
            if ok:
                self.progress = 100
            self.finished_at = time.time()
        self.log(message, "SUCCESS" if ok else "ERROR")

    def _worker(self, endpoint):
        mav = None
        try:
            ok, msg, mav = self._run(endpoint)
            self._finish(ok, msg)
        except Exception as e:
            self._finish(False, "Parameter reset stopped: %s" % e)
        finally:
            if mav is not None:
                try:
                    mav.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------ steps
    def _wait_heartbeat(self, mav, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            hb = mav.recv_match(type="HEARTBEAT", blocking=True, timeout=0.5)
            if hb is not None and calib_mgr._is_autopilot_heartbeat(hb):
                try:
                    if hb.get_srcSystem() != getattr(mav, "target_system", hb.get_srcSystem()):
                        continue
                except Exception:
                    pass
                return hb
        return None

    def _send_reset(self, mav):
        """MAV_CMD_PREFLIGHT_STORAGE param1=2. Returns the COMMAND_ACK result or None."""
        for _ in range(3):
            calib_mgr._send_cmd(mav, MAV_CMD_PREFLIGHT_STORAGE, PARAM_RESET_ALL)
            end = time.time() + self.ack_timeout
            while time.time() < end:
                m = mav.recv_match(type=["COMMAND_ACK", "STATUSTEXT"], blocking=True, timeout=0.5)
                if m is None:
                    continue
                if m.get_type() == "STATUSTEXT":
                    t = calib_mgr._text_of(m)
                    if t:
                        self.log("Cube: %s" % t)
                    continue
                if getattr(m, "command", None) == MAV_CMD_PREFLIGHT_STORAGE:
                    return getattr(m, "result", None)
        return None

    def _reboot(self, mav, endpoint, pct_from, pct_to):
        def prog(stage, pct, details):
            self._set(progress=pct_from + (pct_to - pct_from) * max(0, min(100, pct)) / 100.0,
                      message=details if isinstance(details, str) else None)
        ok, new_mav, msg = self.reboot_fn(mav, timeout=90.0, endpoint=endpoint, log_cb=self.log,
                                          progress_cb=prog)
        if not ok or new_mav is None:
            raise RuntimeError("The Cube did not come back after the reboot (%s). Power-cycle the Solo, "
                               "then check the Firmware tab." % msg)
        if self.settle_secs:
            time.sleep(self.settle_secs)       # let the parameters finish loading
        return new_mav

    def _apply_essentials(self, mav):
        """Write the Solo-essential values that differ. Returns (changed, problems)."""
        changed = []
        problems = []
        for name, want in SOLO_ESSENTIALS:
            use = name
            cur = self.read_fn(mav, name, timeout=2.0)
            if cur is None and name in SOLO_ESSENTIAL_ALIASES:
                use = SOLO_ESSENTIAL_ALIASES[name]
                cur = self.read_fn(mav, use, timeout=2.0)
            if cur is None:
                problems.append("%s could not be read" % name)
                self.log("%s: no answer from the Cube (not changed)." % name, "WARNING")
                continue
            if _same(cur, want):
                self.log("%s = %s (Solo default, OK)" % (use, _fmt(cur)))
                continue
            if self.write_fn(mav, use, want, timeout=2.0):
                changed.append(use)
                self.log("%s %s -> %s (Solo-essential setting re-applied)" % (use, _fmt(cur), _fmt(want)), "WARNING")
            else:
                problems.append("%s could not be set to %s" % (use, _fmt(want)))
                self.log("%s: could not set it to %s (still %s)." % (use, _fmt(want), _fmt(cur)), "ERROR")
        return changed, problems

    def _run(self, endpoint):
        self.log("Restore all default parameters: started.", "HEADER")
        mav = self.connect_fn(endpoint=endpoint, timeout=5.0)
        if not mav:
            return False, "Could not reach the Cube over MAVLink. Nothing was changed.", None

        hb = self._wait_heartbeat(mav)
        if hb is not None and (getattr(hb, "base_mode", 0) or 0) & MAV_MODE_FLAG_SAFETY_ARMED:
            return False, "The vehicle is ARMED. Disarm before restoring default parameters. Nothing was changed.", mav

        # 1. backup
        self._set(stage="backup", progress=5, message="Downloading every parameter for a backup...")
        self.log("Downloading every parameter for a backup (about 30-60 s)...")
        params = {}
        if self.fetch_fn is not None:
            res = self.fetch_fn(mav, log=lambda m: self.log(m))
            params = (res or {}).get("params") or {}
            if res and not res.get("ok") and params:
                self.log("Backup is incomplete: %s" % res.get("message", ""), "WARNING")
        if not params:
            return False, "Could not download the parameters for a backup. Nothing was changed. Try again.", mav
        path = os.path.join(backup_dir(), "param_backup_before_reset_%s.param" % time.strftime("%Y%m%d_%H%M%S"))
        try:
            save_param_file(path, params, "backup before Restore All Default Parameters, %s, %d params" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), len(params)))
        except Exception as e:
            return False, "Could not save the backup (%s). Nothing was changed." % e, mav
        with self.lock:
            self.backup_file = path
            self.backup_count = len(params)
        self.log("[OK] Saved %d parameters to %s" % (len(params), path), "SUCCESS")
        before_boot = params.get("STAT_BOOTCNT")

        # 2. reset
        self._set(stage="reset", progress=30, message="Erasing all parameters (reset to firmware defaults)...")
        self.log("Sending MAV_CMD_PREFLIGHT_STORAGE param1=2 (reset all parameters to defaults)...", "HEADER")
        res = self._send_reset(mav)
        if res != MAV_RESULT_ACCEPTED:
            return False, ("The Cube refused or did not acknowledge the reset (result %s). Nothing was changed."
                           % calib_mgr.RESULT_NAMES.get(res, res)), mav
        self.log("[OK] Parameters erased. They take effect after the reboot.", "SUCCESS")

        # 3. reboot
        self._set(stage="reboot", progress=35, message="Rebooting the Cube...")
        mav = self._reboot(mav, endpoint, 35, 65)
        boot = self.read_fn(mav, "STAT_BOOTCNT", timeout=2.0)
        if boot is not None and before_boot is not None:
            self.log("STAT_BOOTCNT %s -> %s (a low number confirms the reset)" % (_fmt(before_boot), _fmt(boot)))

        # 4. Solo-essential settings
        self._set(stage="essentials", progress=70, message="Checking the Solo link settings (SERIAL1, MAV_SYSID)...")
        changed, problems = self._apply_essentials(mav)
        if changed:
            self._set(stage="reboot2", progress=75, message="Rebooting the Cube so the link settings take effect...")
            mav = self._reboot(mav, endpoint, 75, 92)

        # 5. verify
        self._set(stage="verify", progress=95, message="Checking the result...")
        bad = []
        for name, want in SOLO_ESSENTIALS:
            cur = self.read_fn(mav, name, timeout=2.0)
            if cur is None and name in SOLO_ESSENTIAL_ALIASES:
                cur = self.read_fn(mav, SOLO_ESSENTIAL_ALIASES[name], timeout=2.0)
            if cur is None or not _same(cur, want):
                bad.append("%s=%s (wanted %s)" % (name, "?" if cur is None else _fmt(cur), _fmt(want)))
        self.log("REMINDER: accel, level and compass calibration were erased. Run Step 3 (IMU) and "
                 "Step 4 (Compass) calibration before flying.", "WARNING")
        if bad:
            return False, ("Parameters were reset, but these Solo settings are not right: %s. "
                           "Backup: %s" % (", ".join(bad), os.path.basename(path))), mav
        return True, ("All parameters are back to the firmware defaults (Solo link settings checked). "
                      "Recalibrate the accelerometer (Step 3) and the compass (Step 4) before flying. "
                      "Backup: %s" % os.path.basename(path)), mav


job = ParamResetJob()


def latest_backup_path():
    """The newest backup file, or None."""
    with job.lock:
        if job.backup_file and os.path.isfile(job.backup_file):
            return job.backup_file
    d = backup_dir()
    try:
        names = sorted(n for n in os.listdir(d) if n.startswith("param_backup_before_reset_") and n.endswith(".param"))
    except Exception:
        return None
    return os.path.join(d, names[-1]) if names else None
