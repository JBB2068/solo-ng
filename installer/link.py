# link.py   the setup's connection to the controller and the Solo: Wi-Fi (netsh on Windows,
# networksetup on a Mac) and SSH (paramiko). Both devices come with the same published factory login; the setup tries
# that first, like Solo Web Utility's installer does, and asks only if it was changed.
# Nothing is stored: no password, no key, no host key (all SoloLinks use the same addresses).
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from xml.sax.saxutils import escape

from engine import LinkError, Stop

HOST = {"controller": "10.1.1.1", "solo": "10.1.1.10"}
FACTORY_WIFI = "sololink"        # printed in 3DR's manual; every SoloLink has it until it is changed
PROFILE = """<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
<name>%s</name><SSIDConfig><SSID><name>%s</name></SSID></SSIDConfig>
<connectionType>ESS</connectionType><connectionMode>manual</connectionMode>
<MSM><security><authEncryption><authentication>WPA2PSK</authentication><encryption>AES</encryption>
<useOneX>false</useOneX></authEncryption><sharedKey><keyType>passPhrase</keyType><protected>false</protected>
<keyMaterial>%s</keyMaterial></sharedKey></security></MSM></WLANProfile>
"""


def netsh(*args):
    try:
        r = subprocess.run(("netsh", "wlan") + args, capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode, r.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def ssids(text):
    """Names after "SSID :" or "SSID 3 :" (the same in every Windows language); not BSSID."""
    return [m.strip() for m in re.findall(r"(?m)^\s*SSID(?: \d+)?\s*:[ \t]*(.+?)\s*$", text) if m.strip()]


class Wifi(object):
    def __init__(self, ui):
        self.ui = ui
        now = ssids(netsh("show", "interfaces")[1])
        self.before = now[0] if now and not now[0].startswith("SoloLink") else None
        self.choice = None       # the owner's pick when several SoloLinks are in reach
        self.reset = set()       # networks whose saved password was replaced by the factory one

    def join(self, ssid=None, factory=False):
        """Connect to this SoloLink, or to the only one in reach. False if that isn't possible."""
        if not ssid:
            found = sorted({s for s in ssids(netsh("show", "networks")[1]) if s.startswith("SoloLink")})
            if not found:
                return False
            if self.choice in found:
                ssid = self.choice
            elif len(found) > 1:
                self.choice = ssid = self.ui.ask("Which controller?", "More than one is switched on.", [(s, s) for s in found[:6]])
                if ssid not in found:
                    raise Stop("Nothing was changed.")
            else:
                ssid = found[0]
        if not re.match(r"^[A-Za-z0-9_ -]{1,32}$", ssid):
            return False
        # A saved network keeps its password. Only a new one, or one whose password was reset
        # by the update, gets the factory password.
        new = netsh("show", "profile", "name=" + ssid)[0] != 0
        if new or (factory and ssid not in self.reset):
            fd, path = tempfile.mkstemp(suffix=".xml")
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(PROFILE % (escape(ssid), escape(ssid), FACTORY_WIFI))
                netsh("add", "profile", "filename=" + path, "user=current")
            finally:
                os.unlink(path)
            if factory:
                self.reset.add(ssid)
        netsh("connect", "name=" + ssid, "ssid=" + ssid)
        for _ in range(12):
            time.sleep(2)
            if port_open(HOST["controller"]):
                return True
        if new:              # not the factory password: let Windows ask for it when the owner connects
            netsh("delete", "profile", "name=" + ssid)
        return False

    def restore(self):
        if self.before:
            netsh("connect", "name=" + self.before)


def mac(*args):
    """A macOS command: (return code, output)."""
    try:
        r = subprocess.run(args, capture_output=True, timeout=40)
        return r.returncode, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return 1, ""


class MacWifi(object):
    """The same as Wifi, with networksetup. Recent macOS hides the names of networks in reach from
    programs without the location permission: then nothing is found, and the setup asks the owner
    to pick SoloLink_... in the Wi-Fi menu (engine.connect), which it notices by itself."""
    def __init__(self, ui):
        self.ui = ui
        self.dev = self.device()
        now = self.current()
        self.before = now if now and not now.startswith("SoloLink") else None
        self.choice = None
        self.reset = set()

    @staticmethod
    def device():
        out = mac("networksetup", "-listallhardwareports")[1]
        m = re.search(r"Hardware Port: (?:Wi-Fi|AirPort)\s*\nDevice: (\S+)", out)
        return m.group(1) if m else "en0"

    def current(self):
        out = mac("networksetup", "-getairportnetwork", self.dev)[1]
        m = re.search(r"Current (?:Wi-Fi|AirPort) Network: (.+)", out)
        if m:
            return m.group(1).strip()
        m = re.search(r"(?m)^\s*SSID : (.+)$", mac("ipconfig", "getsummary", self.dev)[1])
        return m.group(1).strip() if m and "redacted" not in m.group(1) else None

    def in_reach(self):
        rc, out = mac("system_profiler", "SPAirPortDataType", "-json")
        names = set()
        try:
            for card in json.loads(out)["SPAirPortDataType"][0]["spairport_airport_interfaces"]:
                for key in ("spairport_current_network_information", "spairport_airport_other_local_wireless_networks"):
                    nets = card.get(key) or []
                    for n in nets if isinstance(nets, list) else [nets]:
                        if isinstance(n, dict) and n.get("_name"):
                            names.add(n["_name"])
        except (ValueError, KeyError, IndexError, TypeError):
            pass
        return names

    def saved(self, ssid):
        out = mac("networksetup", "-listpreferredwirelessnetworks", self.dev)[1]
        return ssid in [l.strip() for l in out.splitlines()[1:]]

    def join(self, ssid=None, factory=False):
        if not ssid:
            found = sorted(s for s in self.in_reach() if s.startswith("SoloLink"))
            if not found:
                return False
            if self.choice in found:
                ssid = self.choice
            elif len(found) > 1:
                self.choice = ssid = self.ui.ask("Which controller?", "More than one is switched on.", [(s, s) for s in found[:6]])
                if ssid not in found:
                    raise Stop("Nothing was changed.")
            else:
                ssid = found[0]
        if not re.match(r"^[A-Za-z0-9_ -]{1,32}$", ssid):
            return False
        # A saved network keeps its password (in the keychain); a new one, or one whose password
        # was reset by the update, gets the factory password.
        if self.saved(ssid) and not (factory and ssid not in self.reset):
            mac("networksetup", "-setairportnetwork", self.dev, ssid)
        else:
            mac("networksetup", "-setairportnetwork", self.dev, ssid, FACTORY_WIFI)
            if factory:
                self.reset.add(ssid)
        for _ in range(12):
            time.sleep(2)
            if port_open(HOST["controller"]):
                return True
        return False

    def restore(self):
        if self.before:
            mac("networksetup", "-setairportnetwork", self.dev, self.before)


if sys.platform == "darwin":
    Wifi = MacWifi      # noqa: F811


def port_open(ip, port=22, timeout=2.0):
    try:
        socket.create_connection((ip, port), timeout).close()
        return True
    except OSError:
        return False


class SshLink(object):
    def __init__(self, ui, factory_login):
        self.ui, self.factory = ui, factory_login
        self.wifi = Wifi(ui)
        self.known = {}          # device -> the password that worked
        self.clients = {}

    def up(self, dev):
        return port_open(HOST[dev])

    def join(self, ssid, factory=False):
        self.clients.clear()
        return self.wifi.join(ssid, factory)

    def password(self, dev):
        return self.known.get(dev, self.factory)

    def login(self, dev, ask=True):
        import paramiko
        c = self.clients.pop(dev, None)
        if c:
            c.close()
        tries = []
        for p in (self.known.get(dev), self.factory):
            if p and p not in tries:
                tries.append(p)
        asked = 0
        while True:
            for p in tries:
                for attempt in range(3):
                    c = paramiko.SSHClient()
                    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                    try:
                        c.connect(HOST[dev], username="root", password=p, timeout=12, banner_timeout=20,
                                  auth_timeout=20, look_for_keys=False, allow_agent=False)
                        c.get_transport().set_keepalive(15)
                        self.clients[dev], self.known[dev] = c, p
                        return
                    except paramiko.AuthenticationException:
                        c.close()
                        break
                    except (paramiko.SSHException, OSError, EOFError) as e:
                        c.close()
                        if attempt == 2:
                            raise LinkError("%s" % e)
                        time.sleep(2)
            if not ask:
                raise LinkError("the login was refused")
            name = "Solo" if dev == "solo" else dev
            p = self.ui.ask_password("The %s's password" % name,
                                     "The standard password doesn't work on this %s, so it was changed.\n"
                                     "Type its root (SSH) password." % name + ("\nThat one was not right." if asked else ""))
            asked += 1
            if not p or asked > 4:
                raise Stop("No login on the %s. Nothing was changed." % dev)
            tries = [p]

    def client(self, dev):
        c = self.clients.get(dev)
        if not c or not c.get_transport() or not c.get_transport().is_active():
            self.login(dev, ask=False)
        return self.clients[dev]

    def run(self, dev, cmd, timeout=120, tell=None):
        import paramiko
        try:
            ch = self.client(dev).get_transport().open_session(timeout=15)
            ch.set_combine_stderr(True)
            ch.settimeout(5)
            ch.exec_command(cmd)
            end, out, rest = time.time() + timeout, [], b""
            while True:
                try:
                    part = ch.recv(8192)
                except socket.timeout:
                    if time.time() > end:
                        ch.close()
                        raise LinkError("no answer for %d s" % timeout)
                    continue
                if not part:
                    break
                out.append(part)
                if tell:
                    rest += part
                    while b"\n" in rest:
                        line, rest = rest.split(b"\n", 1)
                        tell(line.decode("utf-8", "replace").rstrip())
            rc = ch.recv_exit_status()
            if rc == -1:
                raise LinkError("connection lost")
            return rc, b"".join(out).decode("utf-8", "replace").replace("\r", "")
        except (paramiko.SSHException, OSError, EOFError) as e:
            self.clients.pop(dev, None)
            raise LinkError("%s" % (e or type(e).__name__))

    def put(self, dev, src, dst, progress=None):
        import io
        import paramiko
        try:
            f = io.BytesIO(src) if isinstance(src, bytes) else open(src, "rb")
            size = len(src) if isinstance(src, bytes) else os.path.getsize(src)
            with f:
                sftp = self.client(dev).open_sftp()
                try:
                    with sftp.open(dst, "wb") as out:
                        out.set_pipelined(False)     # the Solo's old sshd chokes on pipelined writes
                        done = 0
                        while True:
                            part = f.read(32768)
                            if not part:
                                break
                            out.write(part)
                            done += len(part)
                            if progress:
                                progress(done / float(size))
                finally:
                    sftp.close()
        except (paramiko.SSHException, OSError, EOFError) as e:
            self.clients.pop(dev, None)
            raise LinkError("%s" % (e or type(e).__name__))

    def get(self, dev, path):
        import paramiko
        try:
            sftp = self.client(dev).open_sftp()
            try:
                with sftp.open(path, "rb") as f:
                    return f.read()
            finally:
                sftp.close()
        except (paramiko.SSHException, OSError, EOFError) as e:
            raise LinkError("%s" % (e or type(e).__name__))

    def close(self):
        for c in self.clients.values():
            c.close()
        self.clients.clear()
        self.known.clear()
        self.wifi.restore()
