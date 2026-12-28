# core.py   what the setup programs for Windows, Mac and Android share: the texts, the files that
# come with them, and the run on the real devices. The windows are setup_app.py (Windows, Mac)
# and android_main.py with MainActivity.java (phone); the steps are in engine.py.
import contextlib
import os
import re
import shutil
import sys
import tempfile

import camera
import engine
import link
import pack
from pack import md5

ROOT = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))    # payload/, firmware/, ...
if os.path.isdir(os.path.join(ROOT, "files")):           # Mac: all of them in one folder of the app
    ROOT = os.path.realpath(os.path.join(ROOT, "files"))
INTRO = ("This installs Solo-NG on your 3DR Solo controller. First it asks what you want to use the "
         "controller for: the Solo only, an OpenIPC camera only, or both.\n\n"
         "1.  Take the PROPS OFF.\n"
         "2.  Switch on the controller, and the Solo if you use one. Batteries at least half full.\n"
         "3.  %(start)s\n\n"
         "Solo-NG needs Open Solo 4. Where the controller or the Solo still runs older software, the setup "
         "offers to update it (it asks first). OpenIPC only leaves the Solo alone.\n\n"
         "The %(pc)s is offline meanwhile. Only one controller may be switched on.")
PICK = "Tick what you want to install."           # the window with tick boxes (Windows, Mac)
PREPARE = ("Before you start: take the PROPS OFF. Switch on the controller, with the battery at least half "
           "full. The Solo only has to be on if the controller does not have Open Solo 4 yet, or to check the Solo too. Only one controller may be switched on.\n\n"
           "%(start)s The %(pc)s is offline meanwhile. Solo-NG needs Open Solo 4: where older software runs, the "
           "setup offers to update it and asks first.")
_CHECK = "\n\nBefore you fly: with the PROPS OFF, check that every stick moves the right way."
_KEY = ("\n\nOpenIPC uses the radio key that OpenIPC cameras come with, which is public: make your own "
        "once everything works.")
DONE = {      # by the owner's choice (engine.MODES)
    "solo": "Solo-NG is installed on the controller, set up for the Solo.\n\n"
            "It starts as a normal Solo controller. OpenIPC is off; to use an OpenIPC camera later, fit the "
            "5 GHz card and change the power-on mode on the settings page (http://10.1.1.1/controller)." + _CHECK,
    "camera": "Solo-NG is installed on the controller, set up for an OpenIPC camera.\n\n"
              "At power-on it goes straight into OpenIPC 5 GHz mode." + _KEY + _CHECK,
    "both": "Solo-NG is installed on the controller, set up for the Solo and an OpenIPC camera.\n\n"
            "At power-on the controller's screen asks: A = Solo, B = OpenIPC camera. With no answer it "
            "starts the one used last time. You can change this on the settings page (http://10.1.1.1/controller)."
            + _KEY + _CHECK,
    engine.FLASH: "The software on the controller was left as it is.",
}
NO_SOLO = ("\n\nNo Solo was connected, so it was not checked. If it runs something older than Open Solo 4, run this setup "
           "again with the Solo on. If it doesn't connect by itself: ")
CALIBRATE = "\nThe flight controller has new firmware: calibrate level and compass first."
CAMERA = {
    "done": "\n\nThe camera (%(name)s) has OpenIPC's WFB-NG firmware now, set up for this controller (channel %(channel)s). "
            "Its old flash is saved in %(saved)s. Its transmit power is set low for the bench: raise it on the "
            "HDMI menu's camera page before you fly.",
    "setup": "\n\nThe camera (%(name)s) is set up for this controller now (channel %(channel)s); its firmware was not changed. "
             "Its transmit power is set low for the bench: raise it on the HDMI menu's camera page before you fly.",
    "skipped": "\n\nThe camera was not flashed. To do it later, run this setup again and choose your camera.",
}
OLD_UTILITY = ("\nOpen Solo 4 is on the Solo, but the newest Solo Web Utility is not. With both switched on, open "
               "http://10.1.1.1/controller and press Update there.")
PAGE = "http://10.1.1.1/"
NO_PAGE = ("The controller does not answer. Switch it on, connect this %(pc)s to its Wi-Fi (SoloLink_...) and click the "
           "button again.")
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


def open_page(wifi, ssid, tries=10, wait=3):
    """Opens the controller's page in the normal browser. The setup has put the computer back on its own Wi-Fi by now."""
    import time
    import webbrowser
    for i in range(tries):
        if link.port_open(link.HOST["controller"], 80):
            return webbrowser.open(PAGE)
        if i % 4 == 0:
            wifi.join(ssid)
        time.sleep(wait)
    return False


def real_setup(ui, wifi=None, cameras=True):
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
    s = engine.Setup(con, ui, payload(), deploy, mode=getattr(ui, "mode", None),
                     cam=camera.Camera(ui, con) if cameras else None, camera=getattr(ui, "camera", None))
    try:
        mode, flies = s.run()
    finally:
        con.close()
        shutil.rmtree(tmp, ignore_errors=True)
    if mode in ("solo", "both"):             # with a camera only, the controller's Wi-Fi is off
        ui.page = lambda: open_page(con.wifi, s.ssid)
    text = DONE[mode]
    if mode in ("solo", "both") and flies == "camera":
        text += NO_SOLO + engine.PAIR
    if s.old_utility:
        text += OLD_UTILITY
    if ui.new_cube:
        text += CALIBRATE
    if s.cam_note in CAMERA:
        text += CAMERA[s.cam_note] % {"name": s.cam_model if s.cam_model == s.cam_chip else "%s, %s" % (s.cam_model, s.cam_chip), "saved": s.cam_saved,
                                      "channel": (s.cam_cfg or {}).get("channel", "")}
    if mode in ("camera", "both") and not s.card5:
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
