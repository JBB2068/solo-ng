#!/usr/bin/env python
# /opt/solo-openipc/bin/camera_flash.py  (stock Python 2.7 on Artoo)
#
# Automated over-the-air firmware update for an already-flashed OpenIPC wfbng
# camera (10.5.0.10 over the 5.8 GHz WFB-NG tunnel in camera mode).
#
# Triggered by solo-ng-mode.sh when /var/run/solo-openipc-flash-camera exists
# (queued from http://10.1.1.1). Preserves /overlay (no -n) so drone.key,
# wfb.yaml, majestic.yaml, and SSH keys survive and the link comes right back.
# Which firmware: camera_fw.py, from what the camera says it is. Never while the vehicle is armed:
# the sticks go over the same link, and the camera restarts.

import os
import shutil
import subprocess
import sys
import threading
import time

BASE = "/opt/solo-openipc"
DBM = BASE + "/bin/dropbearmulti"
KEY = BASE + "/keys/camera_ed25519"
SSH_HOME = BASE + "/etc/camera-ssh"
HOST = "10.5.0.10"
RC_STATUS = "/var/run/solo-openipc-rc.status"
SETTINGS_FLAG = "/var/run/solo-openipc-settings"
PENDING_FLAG = "/var/run/solo-openipc-flash-camera"
SHOT_FILE = "/var/run/solo-openipc-shot.txt"       # the top bar, rc_bridge.py shows it
RUN_FILE = "/var/run/solo-openipc-flash-camera.run"   # our pid: settings-mode.sh leaves the radio alone
LOG_FILE = "/log/solo-openipc/camera-flash.log"
SU_FILE = "/log/solo-openipc/camera-sysupgrade.log"     # what the camera's updater said, the last copy we got
STATUS_FILE = "/var/run/solo-openipc-camera-flash.status"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import camera_fw
try:
    import screen_page
except ImportError:
    screen_page = None


def log(msg):
    try:
        with open(LOG_FILE, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except IOError:
        pass


class Screen(object):
    """The controller's own screen. The firmware drops a page after 20 s, so it is sent again all the time."""
    def __init__(self):
        self.page = screen_page.Page() if screen_page and screen_page.supported() else None
        self.now = None
        t = threading.Thread(target=self.again)
        t.daemon = True
        t.start()

    def again(self):
        while True:
            now = self.now
            if now and self.page:
                self.page.show(*now)
            time.sleep(4)

    def show(self, title, lines):
        self.now = (title, lines)
        if self.page:
            self.page.show(title, lines)

    def clear(self):
        self.now = None
        if self.page:
            self.page.clear()


screen = None


def show(title, lines, shot_text=""):
    if shot_text:
        try:
            open(SHOT_FILE, "w").write(shot_text[:32] + "\n")
        except IOError:
            pass
    log("screen: %s: %s" % (title.replace("|", " "), "; ".join(lines)))
    if screen:
        screen.show(title, lines)
    try:
        open(STATUS_FILE, "w").write("%s | %s\n" % (title, "; ".join(lines)))
    except IOError:
        pass


def clear_screen():
    if screen:
        screen.clear()
    try:
        os.remove(SHOT_FILE)
    except OSError:
        pass


def other_run():
    """Is another update running?"""
    try:
        pid = open(RUN_FILE).read().strip()
        return pid != str(os.getpid()) and "camera_flash" in open("/proc/%s/cmdline" % pid).read()
    except IOError:
        return False


def armed():
    try:
        return "veh_armed=1" in open(RC_STATUS).read().split()
    except IOError:
        return False


def db_cmd(remote_cmd):
    return [DBM, "dbclient", "-y", "-y", "-i", KEY, "root@" + HOST, remote_cmd]


def run_ssh(remote_cmd, stdin_file=None, timeout=20):
    env = dict(os.environ, HOME=SSH_HOME)
    if not os.path.isdir(SSH_HOME):
        os.makedirs(SSH_HOME)
    fin = open(stdin_file, "rb") if stdin_file else open(os.devnull, "rb")
    try:
        p = subprocess.Popen(db_cmd(remote_cmd), stdin=fin, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=env)
        deadline = time.time() + timeout
        while p.poll() is None and time.time() < deadline:
            time.sleep(0.2)
        if p.poll() is None:
            p.kill()
            p.wait()
            return False, "timeout"
        out, err = p.communicate()
        return p.returncode == 0, (out + "\n" + err).strip()
    finally:
        fin.close()


# What the camera says about itself. boot: a new one after every restart.
ASK = ("echo UP; echo SOC=$(fw_printenv -n soc 2>/dev/null); sed -n 's/^BUILD_PLATFORM=/PLATFORM=/p' /etc/os-release; "
       "echo BOOT=$(cat /proc/sys/kernel/random/boot_id); df -k /tmp | awk 'NR > 1 { print \"FREE=\" $(NF-2) }'; "
       "grep -c '^mtd[0-4]:' /proc/mtd | sed 's/^/MTD=/'")


def camera_says(timeout=10):
    """{SOC, PLATFORM, BOOT, FREE, MTD} or None when it doesn't answer."""
    ok, out = run_ssh(ASK, timeout=timeout)
    if not ok or "UP" not in out.split():
        return None
    return dict(l.strip().split("=", 1) for l in out.split("\n") if "=" in l)


def keep_updater_log(text):
    try:
        with open(SU_FILE, "w") as f:
            f.write(text + "\n")
    except IOError:
        pass


def wait_camera(max_s, title, line, not_boot=None):
    """not_boot: go on waiting while it is still the same start of the camera, and its updater hasn't given up."""
    deadline, last = time.time() + max_s, None
    while time.time() < deadline:
        show(title, [line, "~Waiting for 10.5.0.10..."], "CAM: WAIT")
        v = camera_says()
        if v:
            last = v
            if v.get("BOOT") != not_boot:
                return v
            ok, out = run_ssh("cat /tmp/su.log", timeout=10)
            if ok and out:
                keep_updater_log(out)
                if "Aborting." in out:          # sysupgrade's die()
                    return v
        time.sleep(2)
    return last


class Failed(Exception):
    """(line on the screen, second line, short text)"""


def update(tmp_dir):
    v = wait_camera(90, "Camera Update|link", "Connecting to camera...")
    if not v:
        raise Failed("Camera not answering", "~Check 5.8 GHz power/link", "CAM: TIMEOUT")
    log("camera: %r" % v)
    try:
        name = camera_fw.archive_for(v.get("SOC", ""), v.get("PLATFORM", ""))
    except camera_fw.BadFirmware as e:
        raise Failed("Not a camera I know", "~%s" % e, "CAM: BAD HW")
    if v.get("MTD") != "5":
        raise Failed("Not a camera I know", "~flash layout", "CAM: BAD HW")
    path = os.path.join(camera_fw.DIR, name)
    if not os.path.isfile(path):
        raise Failed("No firmware for this camera", "~Upload %s" % name, "CAM: NO FW")
    log("firmware: %s" % name)
    show("Camera Update|prep", ["Unpacking firmware..."], "CAM: UNPACK")
    try:
        sums = camera_fw.unpack(path, name, tmp_dir)
    except camera_fw.BadFirmware as e:
        raise Failed("Firmware file is bad", "~%s" % e, "CAM: BAD FW")
    need = sum(os.path.getsize(os.path.join(tmp_dir, n)) for n in sums) // 1024 + 1024
    if int(v.get("FREE") or 0) < need:
        raise Failed("Camera has no room", "~%s KB free, %d needed" % (v.get("FREE"), need), "CAM: NO ROOM")

    ok, out = run_ssh("rm -rf /tmp/fw && mkdir -p /tmp/fw", timeout=10)
    if not ok:
        raise Failed("Copy failed", "~Nothing was changed", "CAM: FAIL")
    chip = camera_fw.chip_of(name)
    kernel, rootfs = camera_fw.images(chip)
    for n, label in ((kernel, "kernel"), (rootfs, "rootfs")):
        if armed():
            raise Failed("Vehicle is ARMED", "~Nothing was changed", "CAM: ARMED")
        show("Camera Update|upload", ["Sending %s..." % label, "}Keep everything switched on", "~About 5 minutes"], "CAM: UPLOAD")
        ok, out = run_ssh("cat > /tmp/fw/" + n, stdin_file=os.path.join(tmp_dir, n), timeout=900)
        ok, out = run_ssh("md5sum < /tmp/fw/" + n, timeout=20)
        if not ok or out.split()[:1] != [sums[n]]:
            log("copy of %s: %s" % (n, out))
            raise Failed("Copy failed", "~Nothing was changed", "CAM: FAIL")
        log("%s copied and checked (%s)" % (n, sums[n]))

    if armed():
        raise Failed("Vehicle is ARMED", "~Nothing was changed", "CAM: ARMED")
    show("Camera Update|flashing", ["}Flashing camera...", "}Keep power on (2-3 min)"], "CAM: FLASHING")
    # -z: don't look for a newer sysupgrade on the internet. No -n: keep the settings.
    ok, out = run_ssh("cd /tmp/fw && (nohup sysupgrade -z --kernel=/tmp/fw/%s --rootfs=/tmp/fw/%s > /tmp/su.log 2>&1 "
                      "< /dev/null &); sleep 5; cat /tmp/su.log" % (kernel, rootfs), timeout=25)
    log("sysupgrade started (%s), its output: %s" % (ok, SU_FILE))
    keep_updater_log(out)
    back = wait_camera(300, "Camera Update|flashing", "Writing. Keep power on", not_boot=v.get("BOOT") or "?")
    if not back:
        raise Failed("No answer after update", "~Check camera power/link", "CAM: NO RETURN")
    if back.get("BOOT") == v.get("BOOT"):
        ok, out = run_ssh("cat /tmp/su.log; echo ==; free; ps", timeout=15)
        if ok:
            keep_updater_log(out)
        log("not updated, see %s" % SU_FILE)
        raise Failed("Camera refused update", "~It runs its old firmware", "CAM: REFUSED")
    ok, ver = run_ssh("sed -n 's/^OPENIPC_VERSION=//p' /etc/os-release", timeout=10)
    ver = ver.split()[0] if ok and ver.split() else ""          # dbclient adds its own lines
    log("camera is back: OpenIPC %s" % ver)
    show("Camera Update|done", ["{Camera updated!", "{OpenIPC %s" % ver], "CAM: OK")


def radio_on():
    """Started from the settings page in Settings mode: the card is the phone's Wi-Fi then, not the camera's."""
    if os.path.exists(SETTINGS_FLAG):
        log("settings mode off, radio on")
        show("Camera Update|start", ["Switching to the camera link", "}Keep everything switched on"], "CAM: START")
        time.sleep(3)                   # the page gets its answer first
        subprocess.call(["sh", BASE + "/settings-mode.sh", "off"])


def main():
    global screen
    try:
        os.remove(PENDING_FLAG)
    except OSError:
        pass
    if other_run():
        log("another update is running")
        return 1
    screen = Screen()
    with open(RUN_FILE, "w") as f:
        f.write(str(os.getpid()))
    log("=== camera_flash.py started ===")
    tmp_dir, rc = "/tmp/camfw", 1
    try:
        if armed():
            raise Failed("Vehicle is ARMED", "~Nothing was changed", "CAM: ARMED")
        if not os.path.exists(DBM) or not os.path.exists(KEY):
            raise Failed("Missing SSH client or key", "", "CAM: NO KEY")
        shutil.rmtree(tmp_dir, ignore_errors=True)
        os.makedirs(tmp_dir)
        radio_on()
        update(tmp_dir)
        rc = 0
    except Failed as e:
        line, second, short = e.args
        log("STOP: %s %s" % (line, second))
        show("Camera Update|stopped", ["}" + line] + ([second] if second else []), short)
    except Exception as e:
        log("ERROR: %s: %s" % (type(e).__name__, e))
        show("Camera Update|failed", ["}%s" % str(e)[:34]], "CAM: FAIL")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        try:
            os.remove(RUN_FILE)
        except OSError:
            pass
    time.sleep(60 if rc else 30)        # long enough to be read
    clear_screen()
    return rc


if __name__ == "__main__":
    sys.exit(main())
