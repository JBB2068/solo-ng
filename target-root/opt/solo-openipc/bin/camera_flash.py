#!/usr/bin/env python
# /opt/solo-openipc/bin/camera_flash.py  (stock Python 2.7 on Artoo)
#
# Automated over-the-air firmware update for an already-flashed OpenIPC wfbng
# camera (10.5.0.10 over the 5.8 GHz WFB-NG tunnel in camera mode).
#
# Triggered by solo-ng-mode.sh when /var/run/solo-openipc-flash-camera exists
# (queued from http://10.1.1.1). Preserves /overlay (no -z/-n) so drone.key,
# wfb.yaml, majestic.yaml, and SSH keys survive and the link comes right back.

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import time

BASE = "/opt/solo-openipc"
DBM = BASE + "/bin/dropbearmulti"
KEY = BASE + "/keys/camera_ed25519"
SSH_HOME = BASE + "/etc/camera-ssh"
HOST = "10.5.0.10"
FW_TGZ = "/log/solo-openipc/camera-fw/openipc.ssc30kq-nor-wfbng.tgz"
PENDING_FLAG = "/var/run/solo-openipc-flash-camera"
SHOT_FILE = "/var/run/solo-openipc-shot"
STATUS_FILE = "/var/run/solo-openipc-camera-flash.status"

try:
    sys.path.insert(0, BASE + "/bin")
    import screen_page
except ImportError:
    screen_page = None


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def show(title, lines, shot_text=""):
    if shot_text:
        try:
            open(SHOT_FILE, "w").write(shot_text[:32] + "\n")
        except IOError:
            pass
    if screen_page and screen_page.supported():
        try:
            screen_page.show(title, lines)
        except Exception:
            pass
    try:
        open(STATUS_FILE, "w").write("%s | %s\n" % (title, "; ".join(lines)))
    except IOError:
        pass


def clear_screen():
    if screen_page and screen_page.supported():
        try:
            screen_page.clear()
        except Exception:
            pass


def md5_file(path):
    h = hashlib.md5()
    f = open(path, "rb")
    try:
        while True:
            b = f.read(65536)
            if not b:
                break
            h.update(b)
    finally:
        f.close()
    return h.hexdigest()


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


def wait_camera(max_s, title, line):
    deadline = time.time() + max_s
    while time.time() < deadline:
        show(title, [line, "~Waiting for 10.5.0.10..."], "CAM: WAIT")
        ok, out = run_ssh("echo UP; ipcinfo --chip 2>/dev/null; cat /proc/mtd", timeout=6)
        if ok and "UP" in out:
            return out
        time.sleep(2)
    return None


def main():
    try:
        os.remove(PENDING_FLAG)
    except OSError:
        pass

    log("=== camera_flash.py started ===")
    if not os.path.exists(DBM) or not os.path.exists(KEY):
        log("missing dropbearmulti or camera_ed25519")
        show("Camera Update|error", ["}Missing SSH client or key"], "CAM: NO KEY")
        time.sleep(6)
        clear_screen()
        return 1
    if not os.path.isfile(FW_TGZ):
        log("missing firmware archive: %s" % FW_TGZ)
        show("Camera Update|error", ["}Firmware .tgz not staged", "~Upload at 10.1.1.1"], "CAM: NO FW")
        time.sleep(6)
        clear_screen()
        return 1

    tmp_dir = "/tmp/camfw"
    if os.path.isdir(tmp_dir):
        shutil.rmtree(tmp_dir)
    os.makedirs(tmp_dir)
    try:
        show("Camera Update|prep", ["Unpacking firmware..."], "CAM: UNPACK")
        tf = tarfile.open(FW_TGZ, "r:gz")
        try:
            for name in ("uImage.ssc30kq", "rootfs.squashfs.ssc30kq"):
                tf.extract(name, tmp_dir)
        finally:
            tf.close()

        kernel = os.path.join(tmp_dir, "uImage.ssc30kq")
        rootfs = os.path.join(tmp_dir, "rootfs.squashfs.ssc30kq")
        k_md5 = md5_file(kernel)
        r_md5 = md5_file(rootfs)
        log("extracted kernel=%s (%s) rootfs=%s (%s)" % (kernel, k_md5, rootfs, r_md5))

        info = wait_camera(90, "Camera Update|link", "Connecting to camera...")
        if not info:
            log("camera did not answer at %s within 90 s" % HOST)
            show("Camera Update|timeout", ["}Camera not answering", "~Check 5.8 GHz power/link"], "CAM: TIMEOUT")
            time.sleep(8)
            clear_screen()
            return 1

        if ("ssc33x" not in info and "ssc30kq" not in info) or "mtd4:" not in info:
            log("unexpected camera hardware:\n%s" % info)
            show("Camera Update|aborted", ["}Wrong camera hardware"], "CAM: BAD HW")
            time.sleep(8)
            clear_screen()
            return 1

        show("Camera Update|upload", ["Sending kernel + rootfs", "~Do not power off camera"], "CAM: UPLOAD")
        ok, out = run_ssh("rm -rf /tmp/fw && mkdir -p /tmp/fw", timeout=10)
        if not ok:
            raise RuntimeError("mkdir /tmp/fw failed: %s" % out)

        for local_p, remote_p, expect_md5, label in (
            (kernel, "/tmp/fw/uImage.ssc30kq", k_md5, "kernel"),
            (rootfs, "/tmp/fw/rootfs.squashfs.ssc30kq", r_md5, "rootfs"),
        ):
            show("Camera Update|upload", ["Sending %s..." % label, "~Do not power off camera"], "CAM: UPLOAD")
            ok, out = run_ssh("cat > " + remote_p, stdin_file=local_p, timeout=180)
            if not ok:
                raise RuntimeError("upload %s failed: %s" % (label, out))
            ok, mout = run_ssh("md5sum " + remote_p, timeout=15)
            got = mout.split()[0].lower() if ok and mout else ""
            if got != expect_md5:
                raise RuntimeError("md5 mismatch for %s: got=%s want=%s" % (label, got, expect_md5))
            log("%s uploaded and verified (%s)" % (label, got))

        show("Camera Update|flashing", ["}Flashing camera...", "}Keep power on (60-90 s)"], "CAM: FLASHING")
        log("starting sysupgrade (preserving /overlay)...")
        ok, out = run_ssh(
            "cd /tmp/fw && nohup sysupgrade --kernel=/tmp/fw/uImage.ssc30kq "
            "--rootfs=/tmp/fw/rootfs.squashfs.ssc30kq > /tmp/su.log 2>&1 < /dev/null & sleep 3; cat /tmp/su.log",
            timeout=20,
        )
        log("sysupgrade started (%s): %s" % (ok, out))

        # Wait for reboot to begin before polling
        for sec in range(45, 0, -5):
            show("Camera Update|flashing", ["}Flashing / rebooting...", "~Wait ~%d s" % sec], "CAM: REBOOT")
            time.sleep(5)

        back = wait_camera(120, "Camera Update|reboot", "Waiting for camera to return...")
        if not back:
            log("camera did not return within 120 s after sysupgrade")
            show("Camera Update|check", ["}No answer after reboot", "~Check camera power/link"], "CAM: NO RETURN")
            time.sleep(8)
            clear_screen()
            return 1

        ok, ver = run_ssh("sed -n 's/^OPENIPC_VERSION=//p' /etc/os-release", timeout=10)
        ver_s = ver.strip() if ok and ver.strip() else "updated"
        log("camera is back online: OpenIPC %s" % ver_s)
        show("Camera Update|done", ["{Camera updated!", "{OpenIPC %s" % ver_s], "CAM: OK")
        time.sleep(8)
        clear_screen()
        return 0
    except Exception as e:
        log("ERROR: %s" % e)
        show("Camera Update|failed", ["}%s" % str(e)[:34]], "CAM: FAIL")
        time.sleep(8)
        clear_screen()
        return 1
    finally:
        if os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
