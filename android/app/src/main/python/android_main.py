# android_main.py   the phone's side of the setup: connects installer/ (the same steps as on
# Windows and Mac) with Setup.java, which holds what the screen shows, and Wifi.java.
import sys
import time


def start(files):
    """files: folder with everything that gets installed (unpacked from the app)."""
    sys.frozen, sys._MEIPASS = True, files          # as in the Windows setup: take the files as they are
    import core
    import engine
    core.ROOT = files
    engine.WORDS.update(
        pc="phone", click="tap",
        start="Tap Install. The phone then asks for a device: choose SoloLink_... and tap Connect.",
        join="connect this phone to its Wi-Fi: tap Connect and choose SoloLink_...  If you changed its Wi-Fi "
             "password, use Wi-Fi settings instead.",
        rejoin="tap Connect and choose %s (if that doesn't work: Wi-Fi settings, password sololink).")


def intro():
    import core
    import engine
    return core.INTRO % engine.WORDS


class Ui(object):
    """What engine.py sees; everything goes to Setup.java."""
    def __init__(self, j):
        self.j, self.new_cube = j, False

    def step(self, n): self.j.step(n)
    def say(self, text): self.j.say(text)
    def log(self, text): self.j.log(text)
    def notice(self, text): self.j.notice(text)
    def progress(self, part, text): self.j.progress(-1.0 if part is None else float(part), text or "")
    def busy(self, on): self.j.busy(bool(on))

    def ask(self, title, text, buttons):
        n = self.j.ask(title, text, "\n".join(label for _, label in buttons))
        a = buttons[n][0] if n >= 0 else None
        self.log("%s -> %s" % (title, a))
        return a

    def ask_password(self, title, text):
        a = self.j.askPassword(title, text)
        return None if a is None else str(a)


class Wifi(object):
    def __init__(self, j):
        self.j = j

    def join(self, ssid=None, factory=False):
        import link
        if not self.j.join(ssid or ""):
            return False
        for _ in range(10):
            if link.port_open(link.HOST["controller"], link.PORT["controller"]):
                return True
            time.sleep(2)
        return False

    def restore(self):
        self.j.release()


class NoWifi(object):
    """Only in the test version: fake-devices.py on the computer that runs the emulator."""
    def join(self, ssid=None, factory=False):
        import link
        return link.port_open(link.HOST["controller"], link.PORT["controller"])

    def restore(self): pass


def run(j, wifi, test_host):
    import core
    w = Wifi(wifi)
    if test_host:
        import link
        link.HOST.update(controller=test_host, solo=test_host)
        link.PORT.update(controller=2201, solo=2202)
        w = NoWifi()

    def go(ui):
        if test_host:
            ui.log("check: " + core.check())
        return core.real_setup(ui, w)
    how, text = core.work(Ui(j), go)
    j.end(how == "done", text)
