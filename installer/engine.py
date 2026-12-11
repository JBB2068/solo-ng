# engine.py   what "Solo-NG Setup.exe" does, step by step. No window and no network code here:
# the window is setup_app.py or the phone app, the connection link.py, and test-installer.py replaces both.
#
#   1. connect to the controller (joins its Wi-Fi)
#   2. look for a Solo; if none answers, ask once: Solo or camera
#   3. Open Solo 4.0.0 where something older runs. With an older Solo: Solo Web Utility's own
#      Full Install (Solo, Cube and controller). A controller alone: update-opensolo.sh.
#   4. + 5. the Solo-NG package on the controller and on the Solo (same channel, link id, key)
#   6. restart both and check that they come back
#
# Everything can be run again: what is already done is skipped or simply done again.
import hashlib
import re
import time

STEPS = ["Connect to the controller", "Look for the Solo", "Open Solo 4", "Install on the controller",
         "Install on the Solo", "Restart and check"]
WANT = "4.0.0"
MARK = "/home/root/.solo-ng-setup"        # gone after a clean install: tells old from new
TMP = "/log/solo-ng-install"
FLASH_LOG = "/log/solo-ng-full-install.log"
PAIR = ("Pair the two: hold the Pair button under the Solo for 5 seconds, "
        "then A + B on the controller for 3 seconds.")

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


class Setup(object):
    def __init__(self, link, ui, files, full_deploy, restart=True, sleep=time.sleep, clock=time.time):
        self.link, self.ui, self.files = link, ui, files
        self.full_deploy = full_deploy        # puts Solo Web Utility and the images on the Solo
        self.restart, self.sleep, self.clock = restart, sleep, clock
        self.ssid = None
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
    def run(self):
        ui = self.ui
        ui.step(0)
        cv = self.connect()
        ui.step(1)
        flies = self.find_solo()
        sv = ""
        if flies == "solo":
            sv = self.look_at_solo()
        ui.step(2)
        if (sv and sv != WANT) or cv != WANT:
            self.open_solo(sv, cv)
        ui.step(3)
        self.install_controller(flies)
        ui.step(4)
        if flies == "solo":
            self.install_solo()
        ui.step(5)
        self.finish(flies)
        ui.step(6)
        return flies

    def connect(self):
        ui = self.ui
        if not self.link.up("controller") and not self.link.join(None):
            ui.say("Switch the controller on and " + WORDS["join"] + "  This goes on by itself once you are connected.")
            if not self.wait_for(lambda: self.link.up("controller") or self.link.join(None), 15, 5):
                raise Stop("No controller found. Nothing was changed.")
        ui.say("Connected. Reading the controller...")
        self.link.login("controller")
        v, build = self.version("controller")
        if "controller" not in build:
            raise Stop("The device at 10.1.1.1 is not a 3DR Solo controller. Nothing was changed.")
        rc, out = self.sh("controller", "sed -n 's/^ssid=//p' /etc/hostapd.conf | head -n 1")
        self.ssid = out.strip() if rc == 0 and out.strip().startswith("SoloLink") else None
        if v == WANT:
            self.wait_screen()         # an earlier update may still be finishing
        return v

    def find_solo(self):
        if self.wait_for(lambda: self.link.up("solo"), 0.3, 4):
            return "solo"
        a = self.ui.ask("What will this controller fly?",
                        "No Solo is connected to it right now.",
                        [("solo", "A 3DR Solo"), ("camera", "Only an OpenIPC camera")])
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
        if v == WANT:
            self.wait_cube()
        return v

    # ---------------------------------------------------------------- Open Solo 4
    def open_solo(self, sv, cv):
        ui = self.ui
        pair = bool(sv) and sv != WANT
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
        ui.say("Copying Open Solo 4 to the Solo (about 170 MB, several minutes)...")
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
            return rc == 0 and out.split() == [WANT]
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

        ui.notice(PAIR + "\n\nPlease do it now: without a Solo the controller switches itself off after 10 minutes. "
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
        """The first start on Open Solo 4 writes the controller's screen firmware. A restart then could ruin it."""
        said = [False]

        def screen():
            try:
                if "4.0.0" in self.link.run("controller", "cat /STM_VERSION", timeout=15)[1]:
                    return True
            except LinkError:
                self.link.join(self.ssid)
            if not said[0]:
                said[0] = True
                self.ui.say("The controller is finishing its screen firmware, leave it on...")
            return False
        if not self.wait_for(screen, 12, 10):
            raise Stop("The controller's screen firmware is not up to date yet. Leave it on, then run this again.")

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
                            "lights change colours for a few minutes.")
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
                              "solo-ng-controller/install.sh --vehicle %s" % flies)
        if rc:
            raise Stop("The controller's part was not installed: %s" % last(out))
        rc, out = self.sh("controller", "iw phy phy0 info | grep -F 'MHz [161]'")
        self.card5 = rc == 0

    def install_solo(self):
        self.ui.say("Installing Solo-NG on the Solo...")
        rc, conf = self.sh("controller", "grep -E '^(CHANNEL|BANDWIDTH|LINK_ID|FEC_START)=' /opt/solo-openipc/etc/openipc.conf")
        opts = ["--set %s=%s" % m for m in re.findall(r"(?m)^(CHANNEL|BANDWIDTH|LINK_ID)=\"?([A-Za-z0-9]+)", conf)]
        m = re.search(r"(?m)^FEC_START=\"?(\d+)/(\d+)", conf)
        if m:
            opts += ["--set VIDEO_FEC_K=" + m.group(1), "--set VIDEO_FEC_N=" + m.group(2)]
        if len(opts) != 5:
            raise Stop("The controller's link settings can't be read. Run this again.")
        key = self.link.get("controller", "/opt/solo-openipc/keys/drone.key")
        if len(key) != 64:
            raise Stop("The controller has no radio key for the Solo. Run this again.")
        rc, out = self.unpack("solo", self.files["solo.tar.gz"], {"drone.key": key},
                              "solo-ng-solo/install.sh --drone-key %s/drone.key %s" % (TMP, " ".join(opts)))
        if rc:
            raise Stop("The Solo's part was not installed: %s" % last(out))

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
        self.sh("controller", "sync; touch /tmp/solo-ng-before; (sleep 2; reboot) >/dev/null 2>&1 &")
        if flies == "camera" and self.card5:
            return                       # it starts in camera mode: no SoloLink Wi-Fi to check over
        ui.say("Restarting. Please wait about 2 minutes...")
        self.sleep(25)

        def back():
            try:
                if not self.link.up("controller"):
                    self.link.join(self.ssid)
                    return False
                self.link.login("controller", ask=False)
                # /tmp is empty after a restart, boot.done is written when Solo-NG has started
                return self.link.run("controller", "[ ! -e /tmp/solo-ng-before ] && [ -e /var/run/solo-openipc-boot.done ]", timeout=15)[0] == 0
            except LinkError:
                return False
        if not self.wait_for(back, 6, 8):
            raise Stop("Everything is installed, but the controller did not come back on its Wi-Fi. "
                       "Switch it off and on, and look at its screen.")
        if flies == "solo" and not self.wait_for(lambda: self.link.up("solo"), 4, 8):
            raise Stop("Everything is installed and the controller works, but the Solo has not connected yet. " + PAIR)


def last(out):
    lines = [l.strip() for l in out.strip().split("\n") if l.strip()]
    stop = [l for l in lines if l.startswith("STOP")]
    return (stop or lines or ["no answer"])[-1].replace("STOP: ", "")
