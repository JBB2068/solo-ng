# engine.py   what "Solo-NG Setup.exe" does, step by step. No window and no network code here:
# the window is setup_app.py or the phone app, the connection link.py, and test-installer.py replaces both.
#
#   0. before anything else, the owner chooses what the controller is set up for (MODES):
#      Solo only, OpenIPC camera only, or both (the controller screen asks at power-on)
#   1. connect to the controller (joins its Wi-Fi)
#   2. look for a Solo (not for OpenIPC only); with both and no Solo, ask: wait or go on without
#   3. Open Solo 4.0.0 where something older runs. With an older Solo: Solo Web Utility's own
#      Full Install (Solo, Cube and controller). A controller alone: update-opensolo.sh.
#   4. + 5. the Solo-NG package on the controller and on the Solo (same channel, link id, key)
#   6. restart both and check that they come back
#   7. OpenIPC only / both: flash OpenIPC's WFB-NG firmware onto the camera (Ethernet to the owner's
#      router) and give it the controller's radio key, channel, link id and camera-page key
#      (camera.py does the network; the firmware is downloaded before step 1, while still online)
#
# Everything can be run again: what is already done is skipped or simply done again.
import base64
import hashlib
import re
import time

STEPS = ["Connect to the controller", "Look for the Solo", "Open Solo 4", "Install on the controller",
         "Tidy up the Solo", "Restart and check", "Flash the camera"]
WANT = "4.0.0"                       # oldest Open Solo that Solo-NG runs on; never downgrade a newer one


def new_enough(v):
    """True if Open Solo version v ('4.0.0', '4.1.0', ...) is WANT or later."""
    def nums(s):
        try:
            return [int(p) for p in s.strip().split('-')[0].split('.')]
        except ValueError:
            return []
    have = nums(v or '')
    return bool(have) and have >= nums(WANT)
MARK = "/home/root/.solo-ng-setup"        # gone after a clean install: tells old from new
TMP = "/log/solo-ng-install"
FLASH_LOG = "/log/solo-ng-full-install.log"
PAIR = ("Pair the two: hold the Pair button under the Solo for 5 seconds, "
        "then A + B on the controller for 3 seconds.")
# The Solo updates its Cube at its first start on Open Solo. Seen on a real Solo: pairing worked during that, but the
# controller only saw the Solo after the Solo had been restarted.
# On some Solos, mostly ones that were never updated, the lights never stop (Jon, 2026-12-27): the Cube stays in its
# bootloader until the Solo is switched off and on. 10 minutes is what Solo Web Utility's manual says too.
LIGHTS = ("The Solo is now updating its flight controller: its arm lights change colour for a few minutes. "
          "Leave it switched on.\n\n"
          "1.  Wait until the arm lights have stopped changing colour. On some Solos, mostly ones that were never updated "
          "before, they never stop: if they still change after 10 full minutes, switch the Solo off, wait 5 seconds and "
          "switch it on again.\n"
          "2.  Hold the Pair button under the Solo for 5 seconds, then A + B on the controller for 3 seconds.\n"
          "3.  Not connected a minute later? Switch the Solo off and on, but not while its lights change colour, "
          "unless the 10 minutes are over.\n\n"
          "If the controller switches itself off while it waits, switch it on again.")

# What the controller can be set up for: answer -> (button, VEHICLE on the controller, what it means).
MODES = [
    ("solo", "Solo only", "solo",
     "Solo only: a normal Solo controller with the Solo-NG extras (2.4 GHz, the original Wi-Fi card is fine). "
     "OpenIPC stays off; it can be switched on later on the settings page."),
    ("camera", "OpenIPC only", "camera",
     "OpenIPC only: a 5 GHz WFB-NG ground station for an OpenIPC camera, no Solo. Needs the 5 GHz "
     "card (WLE200NX). The Solo is not touched."),
    ("both", "Both", "ask",
     "Both: at power-on the controller's screen asks: A = Solo, B = OpenIPC camera (no answer: the one "
     "used last time). OpenIPC needs the 5 GHz card (WLE200NX)."),
]
VEHICLE = {m[0]: m[2] for m in MODES}
# While the controller isn't found again after its restart.
RECONNECT = ("The controller's Wi-Fi is not back yet. Please do this:\n"
             "1.  On the controller, hold Preset 1 + Preset 2 for 3 seconds (Settings mode: turns its Wi-Fi on).\n"
             "2.  On this %(pc)s, open the Wi-Fi list and connect to %(wifi)s (password sololink, unless you changed it).\n"
             "The setup goes on by itself once it is connected.")
FLASH = "flash"          # only the camera's firmware: the controller keeps the Solo-NG it has
CAMQ = "Do you want to flash an OpenIPC camera?"


def picked(solo, openipc, camera):
    """The tick boxes of the Windows and Mac window -> (mode, camera) for Setup; mode None: nothing ticked."""
    mode = ("both" if openipc else "solo") if solo else "camera" if openipc else FLASH if camera else None
    return mode, "yes" if camera else "no"


def unused(mode, camera):
    """The numbers of the STEPS that this choice leaves out."""
    if mode == FLASH:
        return {1, 2, 3, 4, 5}
    return ({1, 4} if mode == "camera" else set()) | (set() if camera == "yes" else {6})


# The camera chips there is firmware for (OpenIPC builder's generic WFB-NG build of each), and the
# cameras they are in. The setup reads the chip from the camera.
CHIPS = [("ssc30kq", "Eachine Sphere Link"),
         ("ssc338q", "RunCam WiFiLink 1 and 2, EMAX Wyvern Link, Caddx Fly, OpenIPC Thinker, Mario and URLLC AIO")]
# Cameras known by chip and image sensor. Others with the same two parts look the same: "most likely".
MODELS = {("ssc30kq", "imx335"): "Eachine Sphere Link", ("ssc338q", "imx415"): "RunCam WiFiLink 2"}
# What a camera says about itself. Not from ipcinfo: that says ssc33x for both chips.
CAM_ABOUT = ("echo SENSOR=$(lsmod 2>/dev/null | sed -n 's/^sensor_\\([a-z0-9]*\\)_.*/\\1/p' | head -n 1); "
             "sed -n 's/^OPENIPC_VERSION=/VERSION=/p;s/^BUILD_OPTION=/BUILD=/p' /etc/os-release")
BASE = "/opt/solo-openipc"
# The camera's settings besides the radio link (docs/air-unit-settings.md). txpower 20 is a bench
# level; the HDMI menu's camera page raises it.
CAM_SETUP = """set -e
for f in /etc/wfb.yaml /etc/majestic.yaml /etc/rc.local; do [ -f $f ] && [ ! -f $f.bak ] && cp -p $f $f.bak; done
y() { yaml-cli -i /etc/wfb.yaml -s "$1" "$2"; }
y .wireless.channel %(channel)s
y .wireless.width %(width)s
y .wireless.txpower 20
y .wireless.mlink 1500
y .wireless.link_control none
y .broadcast.mcs_index 1
y .broadcast.stbc 0
y .broadcast.ldpc 0
y .broadcast.link_id %(link_id)s
y .telemetry.router mavfwd
y .telemetry.serial ttyS2
sed -i '/alink_drone/d' /etc/rc.local 2>/dev/null || true
cli -s .video0.codec h264
cli -s .video0.size 1280x720
cli -s .video0.fps 30
cli -s .video0.bitrate 4096
cli -s .video0.rcMode cbr
cli -s .video0.gopSize 1
for d in /root/.ssh /etc/dropbear; do
    mkdir -p $d
    grep -qF '%(key)s' $d/authorized_keys 2>/dev/null || echo '%(key)s' >> $d/authorized_keys
    chmod 600 $d/authorized_keys
done
chmod 700 /root/.ssh
grep -q '^root::' /etc/shadow && echo root:12345 | chpasswd
sync
echo "CHANNEL=$(yaml-cli -i /etc/wfb.yaml -g .wireless.channel) LINK_ID=$(yaml-cli -i /etc/wfb.yaml -g .broadcast.link_id)"
echo CAMERA SET UP
"""

# What the texts call things; the Mac and the phone change this (link.py, android_main.py).
WORDS = {
    "pc": "PC", "click": "click",
    "start": "Click Install. This PC connects to the controller's Wi-Fi by itself.",
    "join": "connect this PC to its Wi-Fi: click the Wi-Fi icon in the taskbar and choose SoloLink_...",
    "rejoin": "connect this PC to %s in the Windows Wi-Fi list (standard password).",
}


class Stop(Exception):
    """Ends the setup with a message for the owner."""


class LinkError(Exception):
    """The connection to a device failed or was lost."""


class CameraSteps(object):
    """Step 7: the OpenIPC camera (mixed into Setup)."""

    def ask_camera(self):
        chips = "\n".join("  %s  (%s)" % c for c in CHIPS)
        a = self.ui.ask(CAMQ,
                        "At the end, this setup can put OpenIPC's WFB-NG firmware on a camera and set it up "
                        "for this controller (radio key, channel, link ID, MAVLink, H.264 video). It finds out "
                        "by itself which chip the camera has. These work with the controller:\n%s\n\n"
                        "You need: the camera, a steady power supply for it (not a flight battery that may run "
                        "low) and an Ethernet cable from it to your router. This %s can be on that router's "
                        "Wi-Fi or cable.\n\nEverything on the camera is replaced. A copy of its flash is saved "
                        "on this %s first." % (chips, WORDS["pc"], WORDS["pc"]),
                        [("yes", "Yes, flash a camera"), ("skip", "No camera at this time")])
        if a not in ("yes", "skip"):
            raise Stop("Nothing was changed.")
        self.ui.log("camera: %s" % a)
        return a

    def get_firmware(self):
        """While still online: the firmware for every chip. Without it, the camera step tries again later."""
        self.fw = self.cam.fetch_all()
        if self.fw:
            return
        a = self.ui.ask("The camera firmware could not be downloaded",
                        "This %(pc)s needs the internet for that, once (the firmware is kept for the next time). "
                        "The setup can try again at the end, when this %(pc)s is back on its usual network, or "
                        "set up the controller without the camera." % WORDS,
                        [("later", "Try again at the end"), ("skip", "Go on without the camera")])
        if a == "skip":
            self.camera = self.ui.camera = "skip"
        elif a != "later":
            raise Stop("Nothing was changed.")

    def camera_settings(self):
        """From the controller: its radio settings and keys. The controller then expects the camera there."""
        py = ("import sys, base64\nsys.path.insert(0, '%s/bin')\nimport camera\n"
              "w = camera.link_wanted(camera.read_kv(camera.CONF))\n"
              "print('KEY=' + camera.make_key())\n"
              "print('DRONE=' + base64.b64encode(open('%s/keys/drone.key', 'rb').read()).decode('ascii'))\n"
              "for k in sorted(w): print('%%s=%%s' %% (k, w[k]))\n"
              "camera.write_running(w)\n") % (BASE, BASE)
        rc, out = self.sh("controller", "python - <<'EOF'\n%sEOF" % py, tell=lambda line: None)   # no key in the log
        v = dict(l.split("=", 1) for l in out.strip().split("\n") if "=" in l)
        try:
            key = re.match(r"ssh-ed25519 [A-Za-z0-9+/=]+ solo-ng-controller$", v.get("KEY", "").strip()).group(0)
            drone = base64.b64decode(v["DRONE"].strip())
            ch, lid = int(v["CAMERA_CHANNEL"]), int(v["LINK_ID"])
            width = {"HT20": 20, "HT40": 40}[v.get("BANDWIDTH", "HT20").strip()]
            if rc or len(drone) < 64:
                raise ValueError("drone.key")
        except (AttributeError, KeyError, ValueError, TypeError) as e:
            self.ui.log("controller's camera settings: %s %r" % (type(e).__name__, e))
            if self.mode == FLASH:
                raise Stop("The camera settings of the Solo-NG on this controller could not be read; it may be an older "
                           "version. Tick the controller for an OpenIPC camera too. The camera was not changed.")
            raise Stop("Solo-NG is installed, but the controller's camera settings could not be read. Run this again.")
        self.ui.log("camera link: channel %d, %d MHz, link ID %d" % (ch, width, lid))
        return {"channel": ch, "width": width, "link_id": lid, "key": key, "drone": drone}

    def confirm_camera(self, ip, chip):
        """Shows which camera was found and which firmware it gets. Returns "flash", "skip" or "setup" (it has
        this firmware already and only gets the controller's settings)."""
        rc, out = self.cam.run(CAM_ABOUT)
        v = dict(l.strip().split("=", 1) for l in out.split("\n") if "=" in l)
        sensor = v.get("SENSOR", "").strip()
        model = MODELS.get((chip, sensor))
        self.cam_model = model or chip
        self.ui.log("camera: chip %s, sensor %s, model %s" % (chip, sensor or "unknown", model or "unknown"))
        now = " ".join(x.strip('" ') for x in (v.get("VERSION", ""), v.get("BUILD", "")) if x.strip('" '))
        return self.ui.ask(
            "Flash this camera?",
            "Camera:  %s\nChip:  %s\nImage sensor:  %s\nRuns now:  %s\nAddress:  %s\n\n"
            "Firmware for it:  OpenIPC WFB-NG for %s (openipc.%s-nor-wfbng)\n\n"
            "Flashing saves a copy of its flash first, then replaces everything on it.%s"
            % (model + " (most likely)" if model else "not known; this chip is in: " + dict(CHIPS)[chip], chip,
               sensor or "not known", "OpenIPC " + now if now else "not known", ip, chip, chip,
               "\n\nIt already runs OpenIPC WFB-NG. \"Only set it up\" keeps that and gives it this controller's radio key, "
               "channel and link ID, and the standard video settings." if v.get("BUILD", "").strip('" ') == "wfbng" else ""),
            ([("setup", "Only set it up"), ("flash", "Flash it again")] if v.get("BUILD", "").strip('" ') == "wfbng" else
             [("flash", "Flash it")]) + [("skip", "Don't flash it")])

    def claim(self, ip):
        """New OpenIPC firmware does nothing until its owner has accepted the license and chosen a password.
        The owner types both in an SSH window here: never type or accept anything for them. Returns the chip."""
        ui, cam = self.ui, self.cam
        later = ("The camera has its new firmware, but is not set up for this controller yet. Run this again with only the "
                 "camera ticked: it goes on from there, without flashing it again.")
        steps = ("This is the camera itself, at %s. Only you, its owner, can do this part:\n\n"
                 "1.  Type  view  to read the license.\n"
                 "2.  If you agree to it, type  I agree\n"
                 "3.  Choose a password (at least 8 characters) and type it twice. You don't see it while you type.\n\n"
                 "Keep the password: the camera's web page and SSH need it. The setup doesn't store it, and goes on by itself." % ip)
        note = ""
        for _ in range(10):
            try:
                term = cam.open_terminal(ip)
            except LinkError as e:
                ui.log("terminal: %s" % e)
                raise Stop("The camera at %s does not answer any more. Check its power and Ethernet cable. %s" % (ip, later))
            how = ui.terminal("Finish the camera's first start", note + steps, term)
            ui.log("first start: %s" % how)
            if how == "claimed":
                chip = cam.adopt(term)
                term.close(all=False)
                return chip
            term.close()
            if how is None:
                break
            note = "The camera closed the window before it had a password. Here it is again.\n\n"
        raise Stop(later)

    def flash_camera(self):
        ui, cam = self.ui, self.cam
        cam.home()
        text = ("Now the camera. The controller is ready.\n\n"
                "1.  This %s goes back to its usual network (if it doesn't, connect it yourself).\n"
                "2.  Plug the camera's Ethernet cable into your router.\n"
                "3.  Power the camera from a steady supply, antennas on, and wait a minute for it to start."
                % WORDS["pc"])
        while True:
            a = ui.ask("Connect the camera", text, [("go", "It is connected"), ("skip", "Skip the camera")])
            if a != "go":
                self.cam_note = "skipped"
                return
            ui.say("Looking for the camera on your network...")
            found = []
            self.wait_for(lambda: found.extend(cam.find()) or found or cam.unclaimed, 1.5, 10)
            if not found and cam.unclaimed:
                new = cam.unclaimed[0]
                chip = self.claim(new)
                if chip:
                    found.append((new, chip))
                else:
                    cam.others.append((new, "another chip"))
            if found:
                break
            other = "".join("\n  %s at %s" % (c, ip) for ip, c in cam.others[:3])
            text = (("No camera was found on this %s's network. Is its Ethernet cable in the router, and is "
                     "this %s on that network (not on the controller's Wi-Fi)? A camera that is not running "
                     "OpenIPC yet may need its maker's tool to put OpenIPC on first." % (WORDS["pc"], WORDS["pc"]))
                    + (("\n\nFound, but its chip is not one this setup has firmware for, or it does not say which:" + other) if other else "")
                    + "\n\n" + text)
        ip, chip = found[0]
        if len(found) > 1:
            ip = ui.ask("Which camera?", "More than one camera is on your network. Switch off the ones that should "
                        "not be changed, or choose one.", [(x, "%s (%s)" % (x, c)) for x, c in found[:4]])
            if ip not in dict(found):
                self.cam_note = "skipped"
                return
            chip = dict(found)[ip]
        self.cam_chip = chip
        ui.log("camera at %s: %s" % (ip, chip))
        cam.use(ip)
        what = self.confirm_camera(ip, chip)
        if what == "setup":
            self.set_up_camera("setup")
            return
        if what != "flash":
            self.cam_note = "skipped"
            return
        fw = self.fw.get(chip) or cam.fetch(chip)       # back on the usual network: may be online now
        if not fw:
            raise Stop("The firmware for the camera's chip (%s) could not be downloaded. Connect this %s to the "
                       "internet and run this again. Nothing was changed on the camera." % (chip, WORDS["pc"]))

        rc, out = cam.run("cat /proc/mtd; df -k /tmp | awk 'NR > 1 { print \"TMPFREE=\" $(NF-2) }'")
        mtds = re.findall(r"(?m)^(mtd\d+):", out)
        free = re.search(r"TMPFREE=(\d+)", out)
        need = sum(len(d) for d in fw.values()) // 1024 + 1024
        if rc or not mtds or not free or int(free.group(1)) < need:
            raise Stop("The camera at %s can't take the firmware this way (flash or memory not as expected). "
                       "Nothing was changed on it." % ip)

        ui.say("Saving a copy of the camera's flash on this %s..." % WORDS["pc"])
        sub = "%s-%s" % (chip, time.strftime("%Y%m%d-%H%M%S"))
        for i, m in enumerate(mtds):
            ui.progress(i / float(len(mtds)), "Saving the camera's flash")
            data = cam.read("cat /dev/%s" % m)
            rc, out = cam.run("md5sum < /dev/%s" % m)
            if data is None or out.split()[:1] != [hashlib.md5(data).hexdigest()]:
                raise Stop("The camera's flash could not be saved, so nothing was changed on it. Run this again.")
            self.cam_saved = cam.save(sub, m + ".bin", data)
        ui.progress(None, "")
        ui.log("camera flash saved in " + self.cam_saved)

        ui.say("Copying the firmware to the camera...")
        cam.run("rm -rf /tmp/fw && mkdir -p /tmp/fw")
        for n in sorted(fw):
            cam.put(fw[n], "/tmp/fw/" + n)
        ui.busy(True)
        try:
            ui.say("Writing the firmware. LEAVE THE CAMERA ON: it restarts by itself (about 3 minutes).")
            try:
                cam.run("cd /tmp/fw && (nohup sysupgrade -z -n --kernel=/tmp/fw/uImage.%s "
                        "--rootfs=/tmp/fw/rootfs.squashfs.%s >/tmp/su.log 2>&1 </dev/null &); sleep 5; cat /tmp/su.log"
                        % (chip, chip), timeout=60)
            except LinkError as e:
                ui.log("camera: %s (it is writing)" % e)
            if not self.wait_for(lambda: not cam.alive(), 6, 5):
                log = cam.read("tail -n 3 /tmp/su.log") or b""
                raise Stop("The camera did not take the new firmware, it still runs its old one: %s"
                           % (log.decode("utf-8", "replace").strip().split("\n") or ["no answer"])[-1])
            cam.close()
            self.sleep(30)
            back = []
            self.wait_for(lambda: back.extend(x for x in cam.find(fresh=True) if x[1] == chip) or back or cam.unclaimed, 8, 15)
        finally:
            ui.busy(False)
        if not back and cam.unclaimed:
            new = cam.unclaimed[0]
            if self.claim(new) == chip:
                back.append((new, chip))
        if not back:
            raise Stop("The camera has not come back on your network after its new firmware was written. Leave it "
                       "on for 5 more minutes, then switch it off and on and run this again. Its old flash is saved "
                       "in %s" % self.cam_saved)
        cam.use(ip if ip in dict(back) else back[0][0])
        self.set_up_camera("done")

    def set_up_camera(self, note):
        """The controller's key and radio settings, the standard video settings, and a restart."""
        ui, cam = self.ui, self.cam
        ui.say("Setting up the camera for this controller...")
        c = self.cam_cfg
        cam.put(c["drone"], "/etc/drone.key")
        rc, out = cam.run(CAM_SETUP % c)
        if rc or "CAMERA SET UP" not in out:
            raise Stop("The camera has OpenIPC now, but setting it up did not work: %s. Run this again." % last(out))
        cam.run("sync; (sleep 1; reboot) >/dev/null 2>&1 &")
        cam.close()
        self.cam_note = note


class Setup(CameraSteps):
    def __init__(self, link, ui, files, full_deploy, restart=True, sleep=time.sleep, clock=time.time, mode=None,
                 cam=None, camera=None):
        self.link, self.ui, self.files = link, ui, files
        self.mode = mode                      # MODES; None: asked first thing in run()
        self.cam = cam                        # camera.Camera; None: no camera flashing (the phone)
        self.camera = camera                  # "yes", "skip" or "no" (not wanted); None: asked after the mode
        self.fw = {}                          # the camera firmware {chip: {name: bytes}}
        self.cam_cfg = None                   # what the camera gets from the controller
        self.cam_note = None                  # "done", "skipped", "no firmware"
        self.cam_saved = ""                   # where the camera's old flash was saved
        self.cam_chip = self.cam_model = ""
        self.full_deploy = full_deploy        # puts Solo Web Utility and the images on the Solo
        self.restart, self.sleep, self.clock = restart, sleep, clock
        self.ssid = None
        self.old_utility = False              # the newest Solo Web Utility could not be put on
        self.color = ""
        self.card5 = False

    # ---------------------------------------------------------------- helpers
    def sh(self, dev, cmd, timeout=120, tell=None):
        rc, out = self.link.run(dev, cmd, timeout=timeout, tell=tell)
        self.ui.log("[%s] %s -> %s%s" % (dev, cmd.split("\n")[0][:110], rc, "" if tell else "\n" + out.strip()))
        return rc, out

    def version(self, dev):
        """(version, build name); tries a few times, the Wi-Fi may still be settling."""
        for i in range(4):
            try:
                rc, out = self.sh(dev, "cat /VERSION", timeout=20)
                lines = out.split("\n")
                if rc == 0 and lines[0].strip():
                    return lines[0].strip(), (lines[1].strip() if len(lines) > 1 else "")
            except LinkError as e:
                self.ui.log("%s: %s" % (dev, e))
            self.sleep(4)
        raise Stop("No answer from the %s. Nothing was changed." % dev)

    def put(self, dev, src, dst, what=None):
        """Copy and compare the checksum on the device."""
        data = src if isinstance(src, bytes) else None
        h = hashlib.md5(data if data is not None else b"")
        if data is None:
            with open(src, "rb") as f:
                for part in iter(lambda: f.read(1 << 20), b""):
                    h.update(part)
        for i in range(3):
            try:
                self.link.put(dev, src, dst, (lambda f: self.ui.progress(f, what)) if what else None)
                rc, out = self.sh(dev, "md5sum < %s" % dst, timeout=120)
                if rc == 0 and out.split()[:1] == [h.hexdigest()]:
                    return
                self.ui.log("checksum differs, copying again")
            except LinkError as e:
                self.ui.log("copy to the %s: %s" % (dev, e))
            self.sleep(5)
        raise Stop("Copying to the %s failed. Move the %s closer and run this again." % (dev, WORDS["pc"]))

    def wait_for(self, test, minutes, every=10):
        end = self.clock() + minutes * 60
        while True:
            if test():
                return True
            if self.clock() >= end:
                return False
            self.sleep(every)

    # ---------------------------------------------------------------- the steps
    def choose(self):
        """Asked before anything else happens: what the controller is set up for."""
        a = self.ui.ask("What do you want to use this controller for?",
                        "\n\n".join(m[3] for m in MODES) + "\n\nNothing is changed until you have answered "
                        "every question.", [(m[0], m[1]) for m in MODES])
        if a not in VEHICLE:
            raise Stop("Nothing was changed.")
        self.ui.log("set up for: %s" % a)
        return a

    def run(self):
        """Returns (mode, what was found: "solo" or "camera" when there is no Solo)."""
        ui = self.ui
        if self.mode == FLASH:
            return self.only_camera()
        if self.mode not in VEHICLE:
            self.mode = self.choose()
            ui.mode = self.mode               # "Try again" doesn't ask again
        if self.mode != "solo" and self.cam and self.camera is None:
            self.camera = self.ask_camera()
            ui.camera = self.camera
        if self.camera == "yes":
            self.get_firmware()               # still online: the controller's Wi-Fi has no internet
        ui.step(0)
        cv = self.connect()
        ui.step(1)
        flies = self.find_solo(cv)
        sv = ""
        if flies == "solo":
            sv = self.look_at_solo()
        ui.step(2)
        if (sv and not new_enough(sv)) or not new_enough(cv):
            self.open_solo(sv, cv)
        ui.step(3)
        self.install_controller(flies)
        if self.camera == "yes":
            self.cam_cfg = self.camera_settings()
        ui.step(4)
        if flies == "solo":
            self.tidy_solo()
        ui.step(5)
        self.finish(flies)
        if sv and not new_enough(sv) and self.restart:
            self.newest_utility()
        ui.step(6)
        if self.camera == "yes":
            self.flash_camera()
        elif self.camera == "skip":
            self.cam_note = "skipped"
        ui.step(7)
        return self.mode, flies

    def only_camera(self):
        """The camera's firmware and nothing else; it gets the settings of the Solo-NG on the controller."""
        ui = self.ui
        self.get_firmware()
        if self.camera != "yes":
            raise Stop("Nothing was changed.")
        ui.step(0)
        self.connect()
        rc, out = self.sh("controller", "[ -f %s/bin/camera.py ] && [ -s %s/keys/drone.key ]" % (BASE, BASE))
        if rc:
            raise Stop("This controller does not have Solo-NG yet, and the camera gets its radio settings from it. "
                       "Tick the controller for an OpenIPC camera too. Nothing was changed.")
        self.cam_cfg = self.camera_settings()
        ui.step(6)
        self.flash_camera()
        ui.step(7)
        return self.mode, "camera"

    def connect(self):
        ui = self.ui
        if not self.link.up("controller") and not self.link.join(None):
            ui.say("Switch the controller on and " + WORDS["join"] + "  If it is in OpenIPC mode, its Wi-Fi is off: "
                   "hold Preset 1 + Preset 2 on it for 3 seconds first.  This goes on by itself once you are connected.")
            if not self.wait_for(lambda: self.link.up("controller") or self.link.join(None), 15, 5):
                raise Stop("No controller found. Nothing was changed.")
        ui.say("Connected. Reading the controller...")
        self.link.login("controller")
        v, build = self.version("controller")
        if "controller" not in build:
            raise Stop("The device at 10.1.1.1 is not a 3DR Solo controller. Nothing was changed.")
        rc, out = self.sh("controller", "sed -n 's/^ssid=//p' /etc/hostapd.conf | head -n 1")
        self.ssid = out.strip() if rc == 0 and out.strip().startswith("SoloLink") else None
        if new_enough(v):
            self.wait_screen()         # an earlier update may still be finishing
        return v

    def find_solo(self, cv):
        """"solo", or "camera" when the setup goes on without a Solo. With Open Solo 4 already on the controller
        nothing has to go on the Solo: it is only looked at if it is there."""
        if self.mode == "camera":
            self.ui.say("OpenIPC only: the Solo is left as it is.")
            return "camera"
        if self.wait_for(lambda: self.link.up("solo"), 0.3, 4):
            return "solo"
        if new_enough(cv):
            self.ui.say("No Solo is connected. The controller has Open Solo 4 already, so the Solo is not needed now.")
            return "camera"
        if self.mode == "both":
            a = self.ui.ask("No Solo is connected",
                            "Switch the Solo on and wait for it, or set up the controller now and pair "
                            "the Solo later.",
                            [("solo", "Wait for the Solo"), ("camera", "Go on without the Solo")])
            if a == "camera":
                return "camera"
            if a != "solo":
                raise Stop("Nothing was changed.")
        self.ui.say("Take the props off and switch the Solo on. If it doesn't connect by itself after a minute: " + PAIR)
        if not self.wait_for(lambda: self.link.up("solo"), 15, 5):
            raise Stop("The Solo did not connect. Nothing was changed.")
        return "solo"

    def cube(self):
        """Armed '0', '1' or '?', and the Cube's colour '' if unknown (cube-info.py)."""
        self.put("solo", self.files["cube-info.py"], "/tmp/cube-info.py")
        rc, t = self.sh("solo", "echo VER=$(sed -n 1p /PIX_VERSION); python /tmp/cube-info.py; rm -f /tmp/cube-info.py", timeout=60)
        armed = re.search(r"(?m)^ARMED=([01])", t)
        color = re.search(r"(?m)^BOARD=(black|green)", t)
        # A green Cube never runs 3DR's own firmware (1.x).
        stock = re.search(r"(?m)^VER=\D*1\.\d", t)
        return armed.group(1) if armed else "?", color.group(1) if color else ("black" if stock else "")

    def look_at_solo(self):
        self.link.login("solo")
        v, build = self.version("solo")
        if "3dr-solo" not in build:
            raise Stop("The device at 10.1.1.10 is not a 3DR Solo. Nothing was changed.")
        armed, self.color = self.cube()
        if armed == "1":
            raise Stop("The Solo is ARMED. Disarm it, take the props off and run this again. Nothing was changed.")
        if new_enough(v):
            self.wait_cube()
        return v

    # ---------------------------------------------------------------- Open Solo 4
    def open_solo(self, sv, cv):
        ui = self.ui
        pair = bool(sv) and not new_enough(sv)
        if pair and not self.color:
            a = ui.ask("Which Cube is in the Solo?",
                       "The Cube is the flight controller under the battery. The original is black. "
                       "If you are not sure, stop here and look: the wrong firmware must not go on it.",
                       [("black", "Black"), ("green", "Green")])
            if a not in ("black", "green"):
                raise Stop("Nothing was changed.")
            self.color = a
        text = ("Open Solo 4 has to go on first (the controller runs %s%s). This takes about 20 minutes.\n\n"
                "It erases the settings and the pairing. The Wi-Fi password goes back to the standard one.\n"
                "Nothing may be switched off: batteries at least half full." % (cv, ", the Solo " + sv if sv else ""))
        if pair:
            text += "\n\nPROPS OFF. The flight controller gets new firmware too: calibrate before you fly."
        if ui.ask("Update to Open Solo 4?", text, [("yes", "Update")]) != "yes":
            raise Stop("Nothing was changed.")
        ui.busy(True)              # from here on the window warns before it closes
        try:
            for d in ["controller"] + (["solo"] if pair else []):
                self.sh(d, "touch %s; sync" % MARK)
            if pair:
                ui.new_cube = True             # for the closing text, also after a second try
                self.full_install()
            else:
                self.update_controller()
            self.wait_new(pair, bool(sv))
        finally:
            ui.busy(False)

    def need_room(self, dev, mb):
        rc, out = self.sh(dev, "df -k /log | awk 'NR > 1 { n = $(NF-2) } END { print n + 0 }'")
        if rc or int(out.split()[-1]) < mb * 1024:
            raise Stop("Not enough room on the %s (/log). Nothing was changed." % dev)

    def full_install(self):
        ui = self.ui
        self.need_room("solo", 350)
        self.need_room("controller", 120)
        self.full_deploy(self.link.password("solo"))
        # Its installer only prints problems, so look at the result.
        for path, name in (("/log/firmware/3dr-solo.tar.gz", "3dr-solo.tar.gz"),
                           ("/log/firmware/3dr-controller.tar.gz", "3dr-controller.tar.gz")):
            rc, out = self.sh("solo", "md5sum < %s" % path)
            if out.split()[:1] != [self.files["md5"][name]]:
                raise Stop("Copying Open Solo 4 to the Solo did not work. The Solo still runs its old system. Run this again.")
        # The Solo updates the controller itself and has to be let in there.
        rc, key = self.sh("solo", "cat /home/root/.ssh/id_rsa.pub")
        m = re.match(r"ssh-rsa [A-Za-z0-9+/=]+", key.strip())
        if not m:
            raise Stop("The Solo has no SSH key. The old systems are still in place; run this again.")
        self.sh("controller", "umask 077; mkdir -p /home/root/.ssh; f=/home/root/.ssh/authorized_keys; "
                "grep -qF '%s' $f 2>/dev/null || { [ -s $f ] && echo >> $f; echo '%s' >> $f; }" % (m.group(0), m.group(0)))
        self.put("solo", self.files["full_install.py"], "/tmp/solo-ng-full-install.py")
        ui.say("Updating the flight controller, the Solo and the controller. Leave everything switched on.")

        self.sh("solo", "cd /; rm -f %s; PYTHONIOENCODING=utf-8 nohup python /tmp/solo-ng-full-install.py %s >%s 2>&1 </dev/null &" % (
            FLASH_LOG, "green" if self.color == "green" else "solo", FLASH_LOG))
        read, lost, end = 0, None, self.clock() + 2400
        while self.clock() < end:
            self.sleep(2)
            try:
                rc, out = self.link.run("solo", "tail -n +%d %s" % (read + 1, FLASH_LOG), timeout=15)
                lost = None
            except LinkError as e:
                ui.log("no connection: %s" % e)
                lost = lost or self.clock()
                if self.clock() - lost > 60:       # it has probably restarted: look at the result instead
                    return
                continue
            for line in out.split("\n")[:-1]:      # the last one may not be complete yet
                read += 1
                m = re.match(r"PROGRESS (\d+) (.*)", line)
                if m:
                    ui.progress(int(m.group(1)) / 100.0, m.group(2))
                else:
                    ui.log("  " + line)
                if line.startswith("FULL INSTALL STARTED"):
                    return
                if line.startswith("FAILED"):
                    self.flash_failed(line)
        raise Stop("The update is taking far too long. Leave everything on and look at http://10.1.1.10/ , Firmware Update.")

    def flash_failed(self, line):
        raise Stop("The update did not start: %s\nSwitch the Solo and the controller off and on, then run this again."
                   % line[7:].strip())
    def update_controller(self):
        ui = self.ui
        self.put("controller", self.files["update-opensolo.sh"], "/tmp/update-opensolo.sh")
        rc, out = self.sh("controller", "sh /tmp/update-opensolo.sh prepare", timeout=120)
        if rc:
            raise Stop("The controller is not ready for the update: %s" % last(out))
        ui.say("Copying Open Solo 4 to the controller (75 MB, a few minutes)...")
        self.put("controller", self.files["3dr-controller.tar.gz"], "/log/updates/3dr-controller.tar.gz", "Copying")
        rc, out = self.sh("controller", "sh /tmp/update-opensolo.sh start", timeout=180)
        if "UPDATE STARTED" not in out:
            raise Stop("The update did not start, the controller still runs its old system: %s" % last(out))

    def is_new(self, dev):
        try:
            if not self.link.up(dev):
                return False
            self.link.login(dev, ask=False)
            rc, out = self.link.run(dev, "[ -e %s ] && echo OLD; sed -n 1p /VERSION" % MARK, timeout=15)
            return rc == 0 and len(out.split()) == 1 and new_enough(out.split()[0])
        except LinkError:
            return False

    def wait_new(self, pair, has_solo):
        ui, link = self.ui, self.link
        ui.progress(None, "")
        ui.say("The update is being written. LEAVE EVERYTHING ON. Both restart by themselves; this takes about 10 minutes."
               if pair else
               "The controller is being updated. LEAVE IT ON. It restarts by itself; this takes about 6 minutes.")
        started = self.clock()

        def controller():
            if pair and link.up("solo"):           # the connection was gone when it gave up
                try:
                    rc, out = link.run("solo", "grep '^FAILED' %s" % FLASH_LOG, timeout=15)
                except LinkError:
                    out = ""
                if out.strip():
                    self.flash_failed(out.strip().split("\n")[-1])
            if not link.up("controller"):
                # Later on: the password Windows has saved may be the owner's old one, now reset.
                link.join(self.ssid, factory=self.clock() - started > 420)
            return self.is_new("controller")
        if not self.wait_for(controller, 12, 12):
            ui.say("Still waiting for the controller. Look at its screen, and leave it on. If it shows its normal "
                   "screen, " + WORDS["rejoin"] % (self.ssid or "its Wi-Fi"))
            if not self.wait_for(controller, 25, 12):
                raise Stop("The controller did not come back with Open Solo 4. Leave it on, look at its screen, then run this again.")

        self.wait_screen()
        if not has_solo:
            return

        ui.notice(LIGHTS if pair else
                  PAIR + "\n\nPlease do it now: without a Solo the controller switches itself off after 10 minutes. "
                  "If it doesn't work at once, wait a minute and try again.")
        ui.say("Waiting for the Solo...")

        def solo():
            if not link.up("controller"):
                link.join(self.ssid)
            return self.is_new("solo") if pair else link.up("solo")
        ok = self.wait_for(solo, 30, 8)
        ui.notice("")
        if not ok:
            raise Stop("The Solo did not come back. Leave both on. " + PAIR + " Then run this again: it goes on from here.")
        link.login("solo")
        if pair:
            self.wait_cube()

    def wait_screen(self):
        """The first start on Open Solo 4 writes the controller's screen firmware. A restart then could ruin it.
        Any screen firmware from 4.0.0 on will do: "OpenSolo-4.0.0", "4.1.0", "4.1.0-ng1"."""
        said, seen = [False], [""]

        def screen():
            try:
                v = self.link.run("controller", "cat /STM_VERSION", timeout=15)[1].strip()
                if v != seen[0]:
                    seen[0] = v
                    self.ui.log("screen firmware: " + v)
                if new_enough(v.replace("OpenSolo-", "", 1)):
                    return True
            except LinkError:
                self.link.join(self.ssid)
            if not said[0]:
                said[0] = True
                self.ui.say("The controller is finishing its screen firmware, leave it on...")
            return False
        if not self.wait_for(screen, 12, 10):
            raise Stop("The controller's screen firmware is not up to date yet (it reports %s). Leave it on, then run this again."
                       % (seen[0] or "nothing"))

    def wait_cube(self):
        """A Solo that came from 3DR's own software updates its Cube after the first start."""
        f = "/log/firmware/pending_cube/pending.json"
        said = [False]
        gave_up = [False]

        def done():
            try:
                rc, out = self.link.run("solo", "if [ -e %s ]; then echo WAITING; grep gave_up %s; else echo CLEAR; fi" % (f, f), timeout=15)
            except LinkError:
                self.link.join(self.ssid)
                return False
            if "true" in out.lower():
                gave_up[0] = True
                return True
            if "WAITING" in out and not said[0]:
                said[0] = True
                self.ui.say("The Solo is updating its flight controller. Leave it on: it restarts once more and its "
                            "lights change colours for a few minutes. If they still do after 10 full minutes, switch the "
                            "Solo off, wait 5 seconds and switch it on again.")
            return "CLEAR" in out
        ok = self.wait_for(done, 30, 10)
        if gave_up[0] or not ok:
            raise Stop("The flight controller (Cube) was not updated. Open http://10.1.1.10/ , Firmware Update, "
                       "and run Cube Only. Then run this again. Do not fly before that.")

    # ---------------------------------------------------------------- the packages
    def install_controller(self, flies):
        ui = self.ui
        ui.say("Installing Solo-NG on the controller...")
        rc, out = self.unpack("controller", self.files["controller.tar.gz"], {},
                              "solo-ng-controller/install.sh --vehicle %s --set-vehicle" % VEHICLE[self.mode])
        if rc:
            raise Stop("The controller's part was not installed: %s" % last(out))
        rc, out = self.sh("controller", "iw phy phy0 info | grep -F 'MHz [161]'")
        self.card5 = rc == 0

    def tidy_solo(self):
        """The Solo flies on stock SoloLink only (WFB-NG with the Solo was deleted on
        2026-12-13): nothing is installed on it. An older Solo-NG version put a part
        on the Solo (/opt/solo-openipc, started from /etc/rc.local); remove that."""
        rc, out = self.sh("solo", "[ -f /opt/solo-openipc/uninstall-air.sh ] && echo old")
        if rc != 0 or "old" not in out:
            return
        self.ui.say("Removing the old Solo-NG part from the Solo...")
        rc, out = self.sh("solo", "sh /opt/solo-openipc/uninstall-air.sh --keep-logs")
        if rc:
            raise Stop("The old Solo-NG part could not be removed from the Solo: %s" % last(out))

    def unpack(self, dev, package, extra, command):
        self.sh(dev, "rm -rf %s && mkdir -p %s && chmod 700 %s" % (TMP, TMP, TMP))
        try:
            self.put(dev, package, TMP + "/package.tar.gz", "Copying")
            for name, data in extra.items():
                self.put(dev, data, TMP + "/" + name)
            return self.sh(dev, "cd %s && tar xzf package.tar.gz && sh %s 2>&1" % (TMP, command), timeout=600)
        except LinkError as e:
            raise Stop("The connection to the %s was lost (%s). Run this again." % (dev, e))
        finally:
            try:
                self.sh(dev, "rm -rf %s; sync" % TMP)       # the key must not stay there
            except LinkError:
                pass
            self.ui.progress(None, "")

    # ---------------------------------------------------------------- restart
    def finish(self, flies):
        ui = self.ui
        if not self.restart:
            return
        if flies == "solo":
            if self.cube()[0] == "1":
                raise Stop("Installed, but the Solo is ARMED. Disarm it, then switch both off and on.")
            self.sh("solo", "sync; (sleep 2; reboot) >/dev/null 2>&1 &")
        last_boot = ""
        if self.mode == "both":
            # It asks at power-on, and with no answer starts what was used last time. In OpenIPC mode its Wi-Fi
            # is off and the check below would never see it: so no answer means the Solo, just this once.
            f = BASE + "/etc/last-boot"
            rc, out = self.sh("controller", "cat %s 2>/dev/null; echo solo > %s" % (f, f))
            last_boot = out.strip()
        self.sh("controller", "sync; touch /tmp/solo-ng-before; (sleep 2; reboot) >/dev/null 2>&1 &")
        if self.mode == "camera" and self.card5:
            return                       # it starts in camera mode: no SoloLink Wi-Fi to check over
        ui.say("Restarting. Please wait about 2 minutes..." + (
            " If the controller's screen asks, press A: this setup needs its Wi-Fi once more."
            if self.mode == "both" else ""))
        self.sleep(25)
        started, told = self.clock(), []

        def back():
            try:
                if not self.link.up("controller"):
                    if not told and self.clock() - started > 60:
                        told.append(1)
                        ui.notice(RECONNECT % {"pc": WORDS["pc"], "wifi": self.ssid or "SoloLink_..."})
                    self.link.join(self.ssid)
                    return False
                self.link.login("controller", ask=False)
                # /tmp is empty after a restart, boot.done is written when Solo-NG has started
                return self.link.run("controller", "[ ! -e /tmp/solo-ng-before ] && [ -e /var/run/solo-openipc-boot.done ]", timeout=15)[0] == 0
            except LinkError:
                return False
        ok = self.wait_for(back, 10, 8)
        ui.notice("")
        if not ok:
            raise Stop("Everything is installed, but the controller did not come back on its Wi-Fi. "
                       "If it is in OpenIPC mode, its Wi-Fi is off: hold Preset 1 + Preset 2 for 3 seconds. "
                       "Otherwise switch it off and on, and look at its screen.")
        if last_boot == "camera":
            # boot_ask.py writes the file itself when its question is over, so put the old value back after that.
            self.sh("controller", "(while [ -e /var/run/solo-openipc-asking ]; do sleep 1; done; sleep 1; "
                    "echo camera > %s/etc/last-boot; sync) >/dev/null 2>&1 </dev/null &" % BASE)
        if flies == "solo" and not self.wait_for(lambda: self.link.up("solo"), 4, 8):
            raise Stop("Everything is installed and the controller works, but the Solo has not connected yet. " + PAIR)


    def newest_utility(self):
        """Open Solo's image has a Solo Web Utility in it; the controller carries the newest one."""
        self.ui.say("Installing the newest Solo Web Utility on the Solo...")

        def done():
            try:
                rc, out = self.link.run("controller", "python %s/bin/drone_pkg.py install" % BASE, timeout=700)
            except LinkError:
                self.link.join(self.ssid)
                return False
            self.ui.log("newest utility: %s %s" % (rc, last(out)))
            return rc == 0
        self.old_utility = not self.wait_for(done, 5, 15)      # it needs telemetry: the Solo has just started


def last(out):
    lines = [l.strip() for l in out.strip().split("\n") if l.strip()]
    stop = [l for l in lines if l.startswith("STOP")]
    return (stop or lines or ["no answer"])[-1].replace("STOP: ", "")
