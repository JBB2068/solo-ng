# A Full Install puts new Open Solo on the controller too, with an empty disk. The website and everything else of
# this package is on that disk, so the Solo, whose /log stays, saves it first and puts it back:
#
#   save()     before the install: the controller packs its own programs, settings, radio keys and website
#              password (own-package.sh there) into /log/solo-ng-keep/ here
#   start()    at every start of the Solo: if there is a saved one and the controller runs Open Solo 4
#              without the package, install it and restart the controller. After pairing: before that the two
#              can't reach each other
#
# The saved file holds keys. It is deleted once the controller has its programs again.
import os
import socket
import subprocess
import sys
import tarfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "modules"))
import controller_ssh               # noqa: E402

DIR = os.environ.get("SOLO_PART_KEEP", "/log/solo-ng-keep")
FILE = DIR + "/controller.tgz"
SITE = ("10.1.1.1", 80)
EVERY_S = float(os.environ.get("SOLO_PART_KEEP_S", "15"))
BACK_S = 600.0          # the programs are there this long with a file still saved: the install never happened
NOTE = "The controller's programs are saved on the Solo. After the update, pair again if asked: the website comes back on its own a few minutes later."
PACK = "[ -d /opt/solo-openipc ] || { echo NONE; exit 0; }; exec sh /opt/solo-openipc/own-package.sh"
LOOK = ("sed -n 1p /VERSION; grep -q controller /VERSION && echo controller; "
        "[ -s /opt/solo-openipc/VERSION ] && echo HAS; echo LOOKED")
UNPACK = ("rm -rf /log/solo-ng-keep && mkdir -p /log/solo-ng-keep && chmod 700 /log/solo-ng-keep && "
          "cd /log/solo-ng-keep && tar xzf - && echo UNPACKED")
PUT_BACK = "cd /log/solo-ng-keep && sh solo-ng-controller/put-back.sh && rm -rf /log/solo-ng-keep && sync && echo IS_BACK"


def site_answers():
    try:
        socket.create_connection(SITE, 1.0).close()
        return True
    except (socket.error, socket.timeout):
        return False


def is_open_solo(version):
    """Open Solo 4.0.0 or later, not 3DR's own software."""
    n = version.split(".")[0]
    return n.isdigit() and int(n) >= 4


def _log(msg):
    print("[controller] " + msg)


def _whole(path):
    """Is it a complete package?"""
    try:
        t = tarfile.open(path, "r:gz")
        try:
            names = set(t.getnames())
        finally:
            t.close()
    except (tarfile.TarError, IOError, OSError, EOFError):
        return False
    return all("solo-ng-controller/" + n in names for n in ("VERSION", "install.sh", "put-back.sh", "MANIFEST.md5"))


def save():
    """(ok, text). Takes the Solo some seconds."""
    ok, msg = controller_ssh.ensure_authorized(force=True)
    if not ok:
        return False, msg
    if not os.path.isdir(DIR):
        os.makedirs(DIR)
    os.chmod(DIR, 0o700)
    new = FILE + ".new"
    with open(new, "wb") as f, open(os.devnull) as null:
        p = subprocess.Popen(controller_ssh.ssh_args(PACK, True), stdin=null, stdout=f, stderr=subprocess.PIPE)
        t = threading.Timer(180, p.kill)
        t.start()
        try:
            err = p.communicate()[1]
        finally:
            t.cancel()
    with open(new, "rb") as f:
        if f.read(5).strip() == b"NONE":        # a controller with nothing of ours on it
            os.remove(new)
            return True, ""
    if p.returncode != 0 or not _whole(new):
        os.remove(new)
        return False, "the copy from the controller is not complete: %s" % (
            err.decode("utf-8", "replace").strip()[-150:] or "exit %s" % p.returncode)
    os.rename(new, FILE)
    subprocess.call(["sync"])
    _log("saved its programs, %d KB" % (os.path.getsize(FILE) >> 10))
    return True, NOTE


def _look(armed, there_since):
    """One round. Returns since when the controller has had its programs, or None."""
    rc, out = controller_ssh.run(LOOK, None, 20)
    got = out.split()
    if rc != 0 or "LOOKED" not in got:
        return None
    if "HAS" in got:
        return there_since or time.time()
    if not is_open_solo(got[0]) or "controller" not in got or armed():
        return None
    _log("it has new Open Solo and none of its programs: putting them back")
    with open(FILE, "rb") as f:
        rc, out = controller_ssh.run(UNPACK, f.read(), 240)
    if rc == 0 and "UNPACKED" in out:
        rc, out = controller_ssh.run(PUT_BACK, None, 240)
    _log("\n    ".join(l for l in out.strip().splitlines()[-8:]))
    if "IS_BACK" in out and not armed():
        _log("done, restarting it")
        controller_ssh.run("(sleep 2; reboot) >/dev/null 2>&1 </dev/null &", None, 20)
        os.remove(FILE)
    return None


def _watch(armed):
    since = None
    while os.path.exists(FILE):
        time.sleep(EVERY_S)
        try:
            since = _look(armed, since)
            if since is not None and time.time() - since > BACK_S:
                _log("it has its programs: the saved ones are deleted")
                os.remove(FILE)
        except Exception as e:
            _log("%s: %s" % (type(e).__name__, e))


def start(armed):
    if os.path.exists(FILE):
        t = threading.Thread(target=_watch, args=(armed,))
        t.daemon = True
        t.start()
