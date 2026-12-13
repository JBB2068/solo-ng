# core.py   what the setup programs for Windows, Mac and Android share: the texts, the files that
# come with them, and the run on the real devices. The windows are setup_app.py (Windows, Mac)
# and android_main.py with MainActivity.java (phone); the steps are in engine.py.
import contextlib
import os
import re
import shutil
import sys
import tempfile

import engine
import link
import pack
from pack import md5

ROOT = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))    # payload/, firmware/, ...
if os.path.isdir(os.path.join(ROOT, "files")):           # Mac: all of them in one folder of the app
    ROOT = os.path.realpath(os.path.join(ROOT, "files"))
INTRO = ("This installs Solo-NG on your 3DR Solo controller, and puts Open Solo 4 on the Solo if it needs it.\n\n"
         "1.  Take the PROPS OFF.\n"
         "2.  Switch on the Solo and the controller, batteries at least half full.\n"
         "3.  %(start)s\n\n"
         "The %(pc)s is offline meanwhile. Only one controller may be switched on.")
DONE = {
    "solo": "Solo-NG is installed on the controller.\n\n"
            "With the Solo it works as a normal Solo controller. With the 5 GHz card fitted it can also fly "
            "an OpenIPC camera: choose OpenIPC 5 GHz on its settings page (http://10.1.1.1/).\n\n"
            "Before you fly: with the PROPS OFF, check that every stick moves the right way.",
    "camera": "Solo-NG is installed on the controller.\n\n"
              "It uses the radio key that OpenIPC cameras come with, which is public: make your own "
              "once everything works.\n\n"
              "Before you fly: with the PROPS OFF, check that every stick moves the right way.",
}
CALIBRATE = "\nThe flight controller has new firmware: calibrate level and compass first."
CARD = ("\n\nThis controller has the original 2.4 GHz Wi-Fi card. An OpenIPC camera needs the 5 GHz card "
        "(WLE200NX). Fit it and switch on: nothing has to be installed again.")


def payload():
    f = {n: os.path.join(ROOT, "payload", n) for n in ("controller.tar.gz", "cube-info.py",
                                                       "full_install.py", "update-opensolo.sh")}
    fw = os.path.join(ROOT, "firmware")
    f["3dr-controller.tar.gz"] = os.path.join(fw, "3dr-controller.tar.gz")
    f["md5"] = {}
    for n in ("3dr-solo.tar.gz", "3dr-controller.tar.gz"):
        with open(os.path.join(fw, n + ".md5")) as h:
            f["md5"][n] = h.read().split()[0].lower()
    return f


def version():
    with open(os.path.join(ROOT, "payload", "VERSION")) as f:
        return f.read().strip()


def utility():
    """Solo Web Utility's own installer, used as it is."""
    f = os.path.join(ROOT, "deploy_to_drone.py")
    if os.path.isfile(f):            # Mac, phone: one of the files; on Windows it is built in
        import importlib.util
        spec = importlib.util.spec_from_file_location("deploy_to_drone", f)
        deploy_to_drone = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(deploy_to_drone)
    else:
        import deploy_to_drone
    deploy_to_drone.LOCAL_DIR = deploy_to_drone.EXE_DIR = ROOT     # never files that lie next to the exe
    return deploy_to_drone


class Tell(object):
    """stdout of Solo Web Utility's installer: its lines to the log, its percentages to the bar."""
    def __init__(self, ui):
        self.ui, self.buf, self.name = ui, "", ""

    def write(self, s):
        self.buf += s
        parts = re.split(r"[\r\n]+", self.buf)
        self.buf = parts.pop()
        for p in parts + ([self.buf] if "%" in self.buf else []):
            m = re.search(r"\]\s+(\d+)% \(", p)
            if m:
                self.ui.progress(int(m.group(1)) / 100.0, self.name)
                continue
            m = re.match(r"\s*\[\d+/\d+\] (\S+)", p)
            if m:
                self.name = "Copying " + m.group(1).split("/")[-1]
            if p.strip() and p is not self.buf:
                self.ui.log("  " + p.rstrip())
        return len(s)

    def flush(self): pass


def real_setup(ui, wifi=None):
    """Everything on the real devices; returns the closing text."""
    util = utility()
    ui.log("Solo-NG Setup %s, Solo Web Utility %s" % (version(), util.get_installer_version()))

    def deploy(password):
        # pack.py: the Solo's image is put together first. If that fails, nothing has been sent yet.
        ui.say("Preparing Open Solo 4...")
        root = ROOT
        if sys.platform == "darwin":         # an app may not change itself: work in a copy
            root = os.path.join(tmp, "files")
        try:
            if root != ROOT and not os.path.isdir(root):
                shutil.copytree(ROOT, root)
            pack.restore(root)
        except pack.Damaged as e:
            raise engine.Stop("This program is damaged (%s). Download it again. The update was not started." % e)
        except OSError as e:
            raise engine.Stop("Open Solo 4 could not be prepared (%s). Is there 500 MB of free space on this %s? "
                              "The update was not started." % (e, engine.WORDS["pc"]))
        ui.log("the Solo's image is complete and right: " + md5(os.path.join(root, "firmware", pack.SOLO)))
        util.LOCAL_DIR = util.EXE_DIR = root
        util.PASSWORD, util.SOLO_IP, util.PORT = password, link.HOST["solo"], link.PORT["solo"]
        ui.say("Copying Open Solo 4 to the Solo (about 170 MB, several minutes)...")
        with contextlib.redirect_stdout(Tell(ui)):
            util.main()
    tmp = tempfile.mkdtemp(prefix="solo-ng-")
    con = link.SshLink(ui, util.PASSWORD, wifi)
    s = engine.Setup(con, ui, payload(), deploy)
    try:
        flies = s.run()
    finally:
        con.close()
        shutil.rmtree(tmp, ignore_errors=True)
    text = DONE[flies]
    if ui.new_cube:
        text += CALIBRATE
    if flies == "camera" and not s.card5:
        text += CARD
    return text


def work(ui, start):
    """Runs start(ui) -> closing text. Returns ("done" or "failed", text for the owner)."""
    try:
        return "done", start(ui)
    except engine.Stop as e:
        ui.log("STOP: %s" % e)
        return "failed", str(e)
    except engine.LinkError as e:
        ui.log("connection: %s" % e)
        return "failed", ("The connection was lost. Move the %(pc)s closer, check that everything is on, "
                          "then %(click)s Try again: what is already done is kept." % engine.WORDS)
    except Exception:
        import traceback
        ui.log(traceback.format_exc())
        return "failed", ("Something unexpected happened. Leave everything switched on and %(click)s "
                          "Try again. If it happens again, send us the details (Copy details)." % engine.WORDS)


def check():
    """Is everything that belongs to this program there and undamaged? Returns a line about it."""
    import paramiko
    util = utility()
    if not util.PASSWORD:
        raise ValueError("no factory login")
    p = payload()
    tmp = tempfile.mkdtemp(prefix="solo-ng-")
    try:
        back = pack.restore(ROOT, tmp)       # raises if the Solo's image doesn't come out right
        for n, d in ((pack.SOLO, back), (pack.CTRL, ROOT)):
            f = os.path.join(d, "firmware", n)
            if md5(f if os.path.isfile(f) else os.path.join(ROOT, "firmware", n)) != p["md5"][n]:
                raise ValueError(n + " is damaged")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    app = [x for x, _ in util.build_app_file_list("/x")]
    missing = [x for x in app if not os.path.isfile(os.path.join(ROOT, x))]
    missing += [k for k, v in p.items() if k != "md5" and not os.path.isfile(v)]
    missing += [n for n in util.TREE_DIRS if not os.path.isdir(os.path.join(ROOT, n))]
    fw = os.listdir(os.path.join(ROOT, "firmware"))
    missing += [c for c in ("CubeSolo", "CubeGreen") if not any(c in n and n.endswith(".apj") for n in fw)]
    if missing:
        raise ValueError("missing: " + ", ".join(missing))
    # extract-payload.py's list of what the Windows installer holds: nothing lost, nothing changed.
    listed = os.path.join(ROOT, "payload", "MD5SUMS")
    if os.path.isfile(listed):
        with open(listed) as f:
            for line in f:
                h, name = line.rstrip("\n").split("  ", 1)
                if md5(os.path.join(ROOT, name)) != h:
                    raise ValueError(name + " is damaged")
    return "version %s, utility %s (%d files), paramiko %s" % (
        version(), util.get_installer_version(), len(app), paramiko.__version__)
