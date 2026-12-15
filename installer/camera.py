# camera.py   the setup's connection to an OpenIPC camera on the owner's own network (Ethernet to
# the router): the firmware download, finding the camera, and SSH to it. What is done with it, step
# by step, is in engine.py (flash_camera); test-installer.py replaces this file.
#
# The firmware is OpenIPC builder's "latest" generic WFB-NG build for the camera's chip (the board
# builds, e.g. ssc338q_wfbng_runcam-wifilink, only add an upgrade URL to it). Both are downloaded
# while this computer is still online (before it joins the controller's Wi-Fi) and kept for the next
# run, so a second run works without internet. The chip is read from the camera itself.
import codecs
import hashlib
import io
import os
import re
import socket
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request

import engine
from engine import LinkError, Stop

URL = "https://github.com/OpenIPC/builder/releases/download/latest/"
CHIPS = [c for c, _ in engine.CHIPS]          # the chips there is firmware for
PASSWORDS = ("", "12345")       # fresh OpenIPC (blank root password, dropbear -B), OpenIPC's old default


def cache_dir():
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Caches")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "Solo-NG", "camera-fw")


def backup_dirs():
    """Where the camera's old flash goes, best first."""
    home = os.path.expanduser("~")
    docs = os.path.join(home, "Documents")
    out = [os.path.join(docs if os.path.isdir(docs) else home, "Solo-NG camera backups")]
    if "ANDROID_DATA" in os.environ:            # the phone: its Download folder, if the app may write there
        out.insert(0, "/storage/emulated/0/Download/Solo-NG camera backups")
    return out


def unpack(data, chip):
    """The archive -> {"uImage.<chip>": bytes, "rootfs.squashfs.<chip>": bytes}, checked against the
    .md5sum files that come in it. ValueError if anything is missing or wrong."""
    want = ["uImage." + chip, "rootfs.squashfs." + chip]
    out = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        names = {m.name.lstrip("./"): m for m in t.getmembers() if m.isfile()}
        for n in want:
            if n not in names:
                raise ValueError("%s is not in the archive" % n)
            out[n] = t.extractfile(names[n]).read()
            s = names.get(n + ".md5sum")
            if s is not None:
                h = t.extractfile(s).read().decode("ascii", "replace").split()[:1]
                if h != [hashlib.md5(out[n]).hexdigest()]:
                    raise ValueError("%s does not match its checksum" % n)
    if len(out[want[0]]) < 500000 or len(out[want[1]]) < 2000000:
        raise ValueError("the images are too small")
    return out


def prefixes():
    """{address: prefix length} of this computer, as far as the system tells; {} if it doesn't."""
    out = {}
    try:
        if sys.platform == "win32":
            import ctypes
            size, get = ctypes.c_ulong(0), ctypes.windll.iphlpapi.GetIpAddrTable
            get(None, ctypes.byref(size), 0)
            buf = ctypes.create_string_buffer(size.value)
            if get(buf, ctypes.byref(size), 0) == 0:
                n = struct.unpack_from("<I", buf.raw)[0]
                for i in range(n):           # MIB_IPADDRROW: address, interface, mask, 3 more; 24 bytes
                    ip, _, mask = struct.unpack_from("<4sI4s", buf.raw, 4 + 24 * i)
                    out[socket.inet_ntoa(ip)] = bin(int.from_bytes(mask, "big")).count("1")
        else:
            tool = ["/sbin/ifconfig"] if sys.platform == "darwin" else ["ip", "-4", "addr"]
            text = subprocess.run(tool, capture_output=True, timeout=10).stdout.decode("utf-8", "replace")
            for ip, n in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", text):
                out[ip] = int(n)
            for ip, mask in re.findall(r"inet (\d+\.\d+\.\d+\.\d+) netmask 0x([0-9a-f]{8})", text):
                out[ip] = bin(int(mask, 16)).count("1")
    except (OSError, ValueError, AttributeError, struct.error, subprocess.SubprocessError):
        pass
    return out


def blocks(ip, prefix):
    """The x.y.z parts of the network ip is in. Some routers (192.168.4.1 to 192.168.7.254) use one
    network of four; of a larger one only the four around ip are searched. Unknown prefix: those four too."""
    a, b, c, _ = [int(x) for x in ip.split(".")]
    if prefix is not None and prefix >= 24:
        return ["%d.%d.%d" % (a, b, c)]
    n = 2 if prefix == 23 else 4
    return ["%d.%d.%d" % (a, b, c - c % n + i) for i in range(n)]


def local_nets():
    """The first three numbers of this computer's private IPv4 networks, except the controller's."""
    ips = set()
    try:
        ips.update(a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    try:                       # the network the default route goes out on; sends nothing
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    nets, known = set(), prefixes()
    for ip in ips:
        p = ip.split(".")
        private = p[0] == "10" or p[:2] == ["192", "168"] or (p[0] == "172" and 16 <= int(p[1]) <= 31)
        if len(p) == 4 and private and not ip.startswith("10.1.1."):
            nets.update(blocks(ip, known.get(ip)))
    return sorted(nets)


def dropbear(ip, timeout=0.8):
    """Does an SSH server that says it is dropbear (what OpenIPC runs) answer at ip?"""
    try:
        s = socket.create_connection((ip, 22), timeout)
    except OSError:
        return False
    try:
        s.settimeout(2.5)
        return b"dropbear" in s.recv(128).lower()
    except OSError:
        return False
    finally:
        s.close()


def scan(nets):
    found, lock = [], threading.Lock()
    todo = ["%s.%d" % (n, i) for n in nets for i in range(1, 255)]

    def work():
        while True:
            with lock:
                if not todo:
                    return
                ip = todo.pop()
            if dropbear(ip):
                with lock:
                    found.append(ip)
    threads = [threading.Thread(target=work, daemon=True) for _ in range(128)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sorted(found, key=lambda ip: [int(x) for x in ip.split(".")])


class Camera(object):
    """What engine.Setup asks of the camera (test-installer.py has a pretend one)."""
    def __init__(self, ui, link):
        self.ui, self.link = ui, link
        self.ip, self.client, self.adopted, self.pw = None, None, None, {}

    # ------------------------------------------------------------ firmware
    def fetch_all(self):
        """{chip: {name: bytes}} for every chip there is firmware for now (downloaded or kept)."""
        got = {}
        for chip in CHIPS:
            files = self.fetch(chip)
            if files:
                got[chip] = files
        return got

    def fetch(self, chip):
        """{name: bytes} of the firmware for this chip, or None if there is none (no internet, no copy)."""
        archive = "openipc.%s-nor-wfbng.tgz" % chip
        keep = os.path.join(cache_dir(), archive)
        try:
            self.ui.say("Downloading the OpenIPC camera firmware (%s)..." % chip)
            req = urllib.request.Request(URL + archive, headers={"User-Agent": "Solo-NG-Setup"})
            with urllib.request.urlopen(req, timeout=60) as r:
                size, parts = int(r.headers.get("Content-Length") or 0), []
                while True:
                    part = r.read(1 << 16)
                    if not part:
                        break
                    parts.append(part)
                    if size:
                        self.ui.progress(sum(map(len, parts)) / float(size), "Downloading")
            data = b"".join(parts)
            files = unpack(data, chip)
            os.makedirs(os.path.dirname(keep), exist_ok=True)
            with open(keep + ".new", "wb") as f:
                f.write(data)
            os.replace(keep + ".new", keep)
            self.ui.log("camera firmware %s: %d bytes, md5 %s" % (archive, len(data), hashlib.md5(data).hexdigest()))
            return files
        except (OSError, ValueError, tarfile.TarError) as e:
            self.ui.log("download %s: %s" % (archive, e))
        finally:
            self.ui.progress(None, "")
        try:
            with open(keep, "rb") as f:
                files = unpack(f.read(), chip)
            self.ui.log("using the copy downloaded earlier: " + keep)
            return files
        except (OSError, ValueError, tarfile.TarError) as e:
            self.ui.log("no earlier copy: %s" % e)
            return None

    # ------------------------------------------------------------ the network
    def home(self):
        """Leave the controller's Wi-Fi: back to the network this computer was on."""
        self.link.close()

    def find(self, fresh=False):
        """[(ip, chip)] of the OpenIPC cameras with a chip in CHIPS on this computer's networks that let
        us in. fresh: only cameras just flashed (blank password). self.others: [(ip, chip)] of the
        OpenIPC devices that let us in but have another chip. self.unclaimed: [ip] of new ones that wait
        for their owner to accept the license and choose a password (open_terminal)."""
        nets = local_nets()
        self.ui.log("looking for cameras on %s" % (", ".join(n + ".x" for n in nets) or "no network"))
        found, locked, self.others, self.unclaimed = [], [], [], []
        for ip in scan(nets):
            c = self._login(ip, PASSWORDS[:1] if fresh else (self.pw.get(ip),) + PASSWORDS)
            if not c:
                locked.append(ip)
                continue
            try:
                rc, out = self._run(c, "ipcinfo --chip 2>/dev/null; fw_printenv -n soc 2>/dev/null", 20)
                said = out.decode("utf-8", "replace").strip().lower()
            except LinkError as e:
                said = "(%s)" % e
            self.ui.log("%s: %s" % (ip, said.replace("\n", " ") or "no chip"))
            c.close()
            if "has not been set up yet" in said:
                self.unclaimed.append(ip)
                continue
            chip = [x for x in CHIPS if x in said]
            if chip:
                found.append((ip, chip[0]))
            else:
                self.others.append((ip, said.split("\n")[0][:20] or "unknown"))
        if not found and locked and not fresh:
            for ip in locked[:3]:
                p = self.ui.ask_password("Is the camera at %s?" % ip,
                                         "An OpenIPC device at %s did not take the standard passwords. If it is "
                                         "the camera, type its root password. Otherwise leave this empty." % ip)
                if p:
                    self.pw[ip] = p
                    return self.find()
        self.ui.log("cameras: %s" % (found or "none"))
        return found

    def open_terminal(self, ip):
        """A shell window on a camera that waits for its owner (see Terminal)."""
        self.close()
        c = self._login(ip, PASSWORDS[:1])
        if not c:
            raise LinkError("the camera at %s refused the login" % ip)
        return Terminal(self, ip, c)

    def adopt(self, term):
        """The owner has set the camera up in this terminal: go on over the same login, so the setup never
        needs the new password. Returns the chip, None if it isn't one of CHIPS."""
        rc, out = self._run(term.client, "fw_printenv -n soc 2>/dev/null; ipcinfo --chip 2>/dev/null", 20)
        said = out.decode("utf-8", "replace").strip().lower()
        self.ui.log("%s: set up by its owner; %s" % (term.ip, said.replace("\n", " ")))
        self.client, self.ip, self.adopted = term.client, term.ip, term.ip
        return ([x for x in CHIPS if x in said] or [None])[0]

    def use(self, ip, fresh=False):
        if self.client and self.adopted == ip:
            return
        self.close()
        self.ip = ip
        self.client = self._login(ip, PASSWORDS[:1] if fresh else (self.pw.get(ip),) + PASSWORDS)
        if not self.client:
            raise LinkError("the camera at %s refused the login" % ip)

    def alive(self):
        return bool(self.ip) and dropbear(self.ip, 2)

    def _login(self, ip, passwords):
        import paramiko
        for p in passwords:
            if p is None:
                continue
            c = paramiko.SSHClient()
            c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                c.connect(ip, username="root", password=p, timeout=8, banner_timeout=15, auth_timeout=15,
                          look_for_keys=False, allow_agent=False)
                c.get_transport().set_keepalive(15)
                self.pw[ip] = p
                return c
            except paramiko.AuthenticationException:
                pass
            except (paramiko.SSHException, OSError, EOFError) as e:
                self.ui.log("%s: %s" % (ip, e))
            c.close()
            if not p:            # a blank password is only offered with auth "none"
                try:
                    t = paramiko.Transport((ip, 22))
                    t.start_client(timeout=8)
                    t.auth_none("root")
                    if t.is_authenticated():
                        c = paramiko.SSHClient()
                        c._transport = t
                        self.pw[ip] = p
                        return c
                    t.close()
                except (paramiko.SSHException, OSError, EOFError):
                    pass
        return None

    # ------------------------------------------------------------ commands
    def _run(self, c, cmd, timeout, stdin=None):
        import paramiko
        try:
            ch = c.get_transport().open_session(timeout=15)
            ch.set_combine_stderr(True)
            ch.settimeout(5)
            ch.exec_command(cmd)
            if stdin is not None:
                for i in range(0, len(stdin), 32768):
                    ch.sendall(stdin[i:i + 32768])
                ch.shutdown_write()
            end, out = time.time() + timeout, []
            while True:
                try:
                    part = ch.recv(65536)
                except socket.timeout:
                    if time.time() > end:
                        ch.close()
                        raise LinkError("no answer for %d s" % timeout)
                    continue
                if not part:
                    break
                out.append(part)
            return ch.recv_exit_status(), b"".join(out)
        except (paramiko.SSHException, OSError, EOFError) as e:
            raise LinkError("%s" % (e or type(e).__name__))

    def run(self, cmd, timeout=120):
        if not self.client:
            raise LinkError("not logged in to the camera")
        rc, out = self._run(self.client, cmd, timeout)
        out = out.decode("utf-8", "replace").replace("\r", "")
        self.ui.log("[camera] %s -> %s\n%s" % (cmd.split("\n")[0][:110], rc, out.strip()[-2000:]))
        return rc, out

    def put(self, data, dst):
        """Copy over a plain `cat` (OpenIPC has no SFTP server) and compare the checksum."""
        for i in range(3):
            self._run(self.client, "cat > %s" % dst, 300, stdin=data)
            rc, out = self.run("md5sum %s" % dst)
            if rc == 0 and out.split()[:1] == [hashlib.md5(data).hexdigest()]:
                return
        raise Stop("Copying to the camera failed. Check its Ethernet cable and run this again.")

    def read(self, cmd, timeout=300):
        rc, out = self._run(self.client, cmd, timeout)
        return out if rc == 0 else None

    def save(self, sub, name, data):
        """Into the camera backups folder; returns the folder."""
        for base in backup_dirs():
            folder = os.path.join(base, sub)
            try:
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, name), "wb") as f:
                    f.write(data)
                return folder
            except OSError as e:
                self.ui.log("%s: %s" % (folder, e))
        raise Stop("The camera's flash could not be saved on this device, so nothing was changed on the camera.")

    def close(self):
        if self.client:
            self.client.close()
        self.client = self.adopted = None


class Terminal(object):
    """An SSH window on a camera whose owner has not set it up yet. The camera's own first-start program runs
    in it: it shows the license, and the owner types the acceptance and a password. The setup passes the
    keys on and shows the answers. It never types anything itself and never logs any of it."""
    KEEP = 200000

    def __init__(self, cam, ip, client):
        self.cam, self.ip, self.client = cam, ip, client
        self.text, self.ended, self._rest = "", False, ""
        self.utf8 = codecs.getincrementaldecoder("utf-8")("replace")
        self.ch = client.get_transport().open_session(timeout=15)
        self.ch.get_pty("vt100", 80, 24)
        self.ch.invoke_shell()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while True:
                b = self.ch.recv(4096)
                if not b:
                    break
                self.feed(self.utf8.decode(b))
        except Exception as e:             # the camera was switched off, or the window is closed
            self.cam.ui.log("terminal: %s" % (e or type(e).__name__))
        self.ended = True

    def feed(self, new):
        """What a simple terminal shows of it: no colours or cursor keys, but backspace."""
        new = self._rest + new
        m = re.search(r"\x1b(\[[0-9;?]*)?$", new)         # the rest of it is still on its way
        self._rest = new[m.start():] if m else ""
        new = re.sub(r"\x1b(\[[0-9;?]*[A-Za-z]|[^\[])|[\r\x07\0]", "", new[:m.start()] if m else new)
        text = self.text
        for part in re.split("(\b)", new):
            text = text[:-1] if part == "\b" else text + part
        self.text = text[-self.KEEP:]

    def secret(self):
        """Is it asking for a password now?"""
        last = self.text.rsplit("\n", 1)[-1].lower()
        return "password" in last and last.rstrip().endswith(":")

    def send(self, keys):
        try:
            self.ch.sendall(keys.encode("utf-8"))
        except (OSError, EOFError):
            self.ended = True

    def claimed(self):
        """Has the camera got its password? Only then it runs commands."""
        try:
            rc, out = self.cam._run(self.client, "echo CLAIMED", 10)
            return rc == 0 and b"CLAIMED" in out
        except LinkError:
            return False

    def wait(self, stopped, every=0.1):
        """Until the camera is set up ("claimed"), its program has ended ("ended") or stopped() says so (None).
        stopped() is called often: the phone passes keys and text on in it."""
        ask = time.time() + 3
        while not stopped():
            if self.ended or time.time() > ask:
                if self.claimed():
                    end = time.time() + 2          # let the owner read the last lines
                    while time.time() < end:
                        stopped()
                        time.sleep(every)
                    return "claimed"
                if self.ended:
                    return "ended"
                ask = time.time() + 2
            time.sleep(every)
        return None

    def close(self, all=True):
        """all: the login too, not only the window."""
        try:
            self.ch.close()
            if all:
                self.client.close()
        except Exception:
            pass
