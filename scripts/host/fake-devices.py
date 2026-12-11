#!/usr/bin/env python3
# fake-devices.py [CONTROLLER_PORT SOLO_PORT]   (PC, run from the repo root; contacts no real device)
# A pretend controller and a pretend Solo, both on Open Solo 4, as two real SSH servers on this PC,
# for trying the setup programs from start to finish. They answer like test-installer.py's devices,
# go away for a while when they are restarted, and take the factory login.
#   with --run: runs installer/core.py against them here and checks what was installed.
import importlib.util
import logging
import os
import socket
import sys
import threading
import time

import paramiko

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("ti", "scripts/host/test-installer.py")
ti = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ti)
BOOT = 12
logging.getLogger("paramiko").addHandler(logging.NullHandler())      # the setup only looks whether a port is open
logging.getLogger("paramiko").propagate = False


class Devices(ti.World):
    """test-installer.py's devices on the real clock."""
    def __init__(self, password=None):
        ti.World.__init__(self)
        self.start, self.pw, self.lock, self.links = time.time(), password, threading.RLock(), []

    def up(self, dev):
        return time.time() - self.start >= self.down.get(dev, 0)

    def answer(self, dev, cmd):
        with self.lock:
            self.t = time.time() - self.start
            rc, out = ti.World.run(self, dev, cmd)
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
                rc, out = w.answer(dev, cmd.decode())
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
            a.st_size = 64
            return a
        def close(self):
            if self.new is not None:
                w.files[dev, self.path] = bytes(self.new)

    class Files(paramiko.SFTPServerInterface):
        def open(self, path, flags, attr): return Handle(path, flags)
        def stat(self, path): return Handle(path, 0).stat()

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
    core.ROOT = os.environ["SOLO_NG_FILES"]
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
        def ask(self, title, text, buttons): raise AssertionError("asked: " + title)
        def ask_password(self, title, text): raise AssertionError("asked for a password")
    ui = Ui()
    print(core.check(), flush=True)
    how, text = core.work(ui, lambda u: core.real_setup(u, Wifi()))
    same = {d: w.files.get((d, "/log/solo-ng-install/package.tar.gz")) ==
            open(core.payload()[f], "rb").read() for d, f in (("controller", "controller.tar.gz"), ("solo", "solo.tar.gz"))}
    ok = how == "done" and text == core.DONE["solo"] and ui.steps == [0, 1, 2, 3, 4, 5, 6] and all(same.values())
    if not ok:
        print("\n".join(ui.lines[-40:]), how, text, ui.steps, same)
    print("whole setup against the pretend devices: %s" % ("PASS" if ok else "FAIL"), flush=True)
    os._exit(0 if ok else 1)


if __name__ == "__main__":
    if "--run" in sys.argv:
        run_here()
    ports = [int(a) for a in sys.argv[1:]] or [2201, 2202]
    world = Devices()
    for d, n in zip(("controller", "solo"), ports):
        print("pretend %s on port %d" % (d, serve(world, d, n, "0.0.0.0")), flush=True)
    while True:
        time.sleep(3600)
