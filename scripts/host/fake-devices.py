#!/usr/bin/env python3
# fake-devices.py [--old | --4.1.0] [CONTROLLER_PORT SOLO_PORT]   (PC, run from the repo root; contacts no real device)
# A pretend controller and a pretend Solo, both on Open Solo 4.0.0 (--4.1.0: on that, --old: on 3DR's 2.4.2), as two real SSH servers on this PC,
# for trying the setup programs from start to finish. They answer like test-installer.py's devices,
# go away for a while when they are restarted, and take the factory login.
#   with --run: runs installer/core.py against them here and checks what was installed.
import hashlib
import importlib.util
import io
import logging
import os
import re
import socket
import sys
import tarfile
import threading
import time

import paramiko

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("ti", "scripts/host/test-installer.py")
ti = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ti)
BOOT = 12
OLD = "--old" in sys.argv
NEW = "--4.1.0" in sys.argv
SOLO_TAR = "bd9541ffb79cdb02c6a71dc8e2d6e985"      # Open Solo 4 for the Solo (with Solo Web Utility 1.3.2), unpacked
CTRL_GZ = "5dc6ebaca3776cd4d23d5384861ac0ae"       # as in update-opensolo.sh
logging.getLogger("paramiko").addHandler(logging.NullHandler())      # the setup only looks whether a port is open
logging.getLogger("paramiko").propagate = False


class Devices(ti.World):
    """test-installer.py's devices on the real clock."""
    def __init__(self, password=None):
        ti.World.__init__(self, **(dict(ctrl="2.4.2", solo="2.4.2", pix="1.5.3", board="?") if OLD else
                                      dict(ctrl="4.1.0", solo="4.1.0") if NEW else {}))
        self.start, self.pw, self.lock, self.links = time.time(), password, threading.RLock(), []

    def up(self, dev):
        return time.time() - self.start >= self.down.get(dev, 0)

    def update(self, dev, minutes):
        ti.World.update(self, dev, minutes * 2 / 60.)
        print("%s updates itself" % dev, flush=True)
        threading.Timer(1, self.cut, (dev,)).start()

    def images(self):
        """Is what arrived on the Solo what it would flash? Looks at it like the Solo does."""
        fw = {n: self.files.get(("solo", "/log/firmware/" + n), b"") for n in
              ("3dr-solo.tar.gz", "3dr-solo.tar.gz.md5", "3dr-controller.tar.gz", "3dr-controller.tar.gz.md5")}
        for n in ("3dr-solo.tar.gz", "3dr-controller.tar.gz"):
            assert fw[n + ".md5"].split()[0].decode() == hashlib.md5(fw[n]).hexdigest(), n + " and its .md5"
        with tarfile.open(fileobj=io.BytesIO(fw["3dr-solo.tar.gz"]), mode="r:gz") as t:
            assert any(m.name.endswith("3dr-1080p.squashfs") for m in t.getmembers())
        import gzip
        assert hashlib.md5(gzip.decompress(fw["3dr-solo.tar.gz"])).hexdigest() == SOLO_TAR, "not the Solo's image"
        assert hashlib.md5(fw["3dr-controller.tar.gz"]).hexdigest() == CTRL_GZ, "not the controller's image"
        apj = sorted(p for d, p in self.files if p.endswith(".apj"))
        assert len([p for p in apj if "/protected/" in p]) == 2 and len(apj) == 4, apj
        print("solo: Open Solo 4 images arrived complete, %d Cube files" % len(apj), flush=True)

    def answer(self, dev, cmd):
        with self.lock:
            self.t = time.time() - self.start
            m = re.match(r"cd / && (md5sum|wc -c <) (/log/\S+)", cmd)      # Solo Web Utility's installer
            if m:
                data = self.files.get((dev, m.group(2)))
                if data is None:
                    return 0, ""
                return 0, "%d\n" % len(data) if m.group(1) != "md5sum" else hashlib.md5(data).hexdigest() + "  x\n"
            if "nohup python /tmp/solo-ng-full-install.py" in cmd:
                try:
                    self.images()
                except Exception as e:
                    print("solo: WRONG IMAGE: %s: %s" % (type(e).__name__, e), flush=True)
                    self.flash_rc = 1
            rc, out = ti.World.run(self, dev, cmd)
            if "nohup python /tmp/solo-ng-full-install.py" in cmd:
                self.flash_at = self.t + 5
            if "reboot" in cmd:
                self.down[dev] = self.t + BOOT
                print("%s restarts" % dev, flush=True)
                threading.Timer(1, self.cut, (dev,)).start()
            elif "install.sh" in cmd:
                print("%s: %s" % (dev, cmd.split("&& sh ")[1]), flush=True)
                got = self.files.get((dev, "/log/solo-ng-install/package.tar.gz"), b"")
                print("%s: package of %d bytes" % (dev, len(got)), flush=True)
            return rc, out

    def cut(self, dev):
        for d, t in self.links:
            if d == dev:
                t.close()
        self.links = [x for x in self.links if x[0] != dev]


def serve(w, dev, port, host="127.0.0.1"):
    class Server(paramiko.ServerInterface):
        def get_allowed_auths(self, u): return "password"
        def check_auth_password(self, u, p):
            return paramiko.AUTH_SUCCESSFUL if u == "root" and w.pw in (None, p) else paramiko.AUTH_FAILED
        def check_channel_request(self, k, i): return paramiko.OPEN_SUCCEEDED
        def check_channel_exec_request(self, ch, cmd):
            def go():
                try:
                    rc, out = w.answer(dev, cmd.decode())
                except ti.LinkError:         # it is restarting
                    ch.close()
                    return
                if out:
                    ch.sendall(out.encode())
                ch.send_exit_status(rc)
                ch.close()
            threading.Timer(0.02, go).start()
            return True

    class Handle(paramiko.SFTPHandle):
        def __init__(self, path, flags):
            paramiko.SFTPHandle.__init__(self, flags)
            self.path, self.new = path, bytearray() if flags & (os.O_WRONLY | os.O_RDWR) else None
        def write(self, at, data):
            self.new[at:at + len(data)] = data
            return paramiko.SFTP_OK
        def read(self, at, n):
            data = b"k" * 64 if self.path.endswith("drone.key") else w.files.get((dev, self.path), b"")
            return data[at:at + n] or paramiko.SFTP_EOF
        def stat(self):
            a = paramiko.SFTPAttributes()
            a.st_size = 64 if self.path.endswith("drone.key") else len(w.files.get((dev, self.path), b""))
            return a
        def close(self):
            if self.new is not None:
                w.files[dev, self.path] = bytes(self.new)

    class Files(paramiko.SFTPServerInterface):
        def open(self, path, flags, attr): return Handle(path, flags)
        def stat(self, path):
            there = path.endswith("drone.key") or (dev, path) in w.files
            return Handle(path, 0).stat() if there else paramiko.SFTP_NO_SUCH_FILE

    key = paramiko.ECDSAKey.generate()
    ls = socket.create_server((host, port))

    def go():
        while True:
            c, _ = ls.accept()
            if not w.up(dev):
                c.close()
                continue
            t = paramiko.Transport(c)
            t.add_server_key(key)
            t.set_subsystem_handler("sftp", paramiko.SFTPServer, Files)
            try:
                t.start_server(server=Server())
                w.links.append((dev, t))
            except (paramiko.SSHException, EOFError, OSError):
                pass
    threading.Thread(target=go, daemon=True).start()
    return ls.getsockname()[1]


def run_here():
    """The whole setup as the programs run it, with the files in SOLO_NG_FILES."""
    import core
    import link
    sys.frozen = True            # as in the finished programs: Solo Web Utility takes the images as they are
    core.ROOT = os.environ["SOLO_NG_FILES"]
    if OLD:      # the rebuilt files land in this folder
        assert os.path.isfile(core.ROOT + "/firmware/3dr-solo.delta"), "not packed"
    w = Devices(core.utility().PASSWORD)
    link.HOST.update(controller="127.0.0.1", solo="127.0.0.1")
    link.PORT.update(controller=serve(w, "controller", 0), solo=serve(w, "solo", 0))

    class Wifi(object):
        def join(self, ssid=None, factory=False): return link.port_open("127.0.0.1", link.PORT["controller"])
        def restore(self): pass

    class Ui(object):
        new_cube, steps, lines = False, [], []
        def step(self, n): self.steps.append(n)
        def log(self, t): self.lines.append(t)
        say = log
        def notice(self, t): pass
        def progress(self, part, t): pass
        def busy(self, on): pass
        def ask(self, title, text, buttons):
            if OLD and title == "Update to Open Solo 4?":
                return "yes"
            raise AssertionError("asked: " + title)
        def ask_password(self, title, text): raise AssertionError("asked for a password")
    ui = Ui()
    print(core.check(), flush=True)
    how, text = core.work(ui, lambda u: core.real_setup(u, Wifi()))
    same = {"controller": w.files.get(("controller", "/log/solo-ng-install/package.tar.gz")) ==
            open(core.payload()["controller.tar.gz"], "rb").read(),
            "solo": ("solo", "/log/solo-ng-install/package.tar.gz") not in w.files}    # nothing goes on the Solo
    ok = how == "done" and text == core.DONE["solo"] + (core.CALIBRATE if OLD else "") and ui.steps == [0, 1, 2, 3, 4, 5, 6, 7] and all(same.values())
    if not ok:
        print("\n".join(ui.lines[-40:]), how, text, ui.steps, same)
    print("whole setup against the pretend devices: %s" % ("PASS" if ok else "FAIL"), flush=True)
    os._exit(0 if ok else 1)


if __name__ == "__main__":
    if "--run" in sys.argv:
        run_here()
    ports = [int(a) for a in sys.argv[1:] if not a.startswith("--")] or [2201, 2202]
    world = Devices()
    for d, n in zip(("controller", "solo"), ports):
        print("pretend %s on port %d" % (d, serve(world, d, n, "0.0.0.0")), flush=True)
    while True:
        time.sleep(3600)
