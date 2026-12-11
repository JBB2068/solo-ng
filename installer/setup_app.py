# setup_app.py   the window of "Solo-NG Setup.exe" (built by scripts/host/make-setup-exe.py).
# One button; the work is done by engine.py in the background, questions show up in the window.
#   --selftest FILE   check that everything is inside the exe, write the result to FILE, quit
import contextlib
import hashlib
import os
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import ttk

import engine
import link

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
PAY = os.path.join(HERE, "payload")
MAC = sys.platform == "darwin"


def font(size, bold=False, family=None):
    """Segoe UI on Windows; on a Mac the system font, a little larger (Tk counts 72 dpi there)."""
    if MAC:
        return (family or "Helvetica Neue", size + 2, "bold" if bold else "normal")
    return ((family or ("Segoe UI Semibold" if bold else "Segoe UI")), size)


GREEN, INK, GREY, RED, BG, NOTE = "#3f8a00", "#1c1f1a", "#6b7066", "#b3261e", "#ffffff", "#fff4d6"
INTRO = ("This installs Solo-NG on your 3DR Solo controller, and on the Solo if you have one.\n\n"
         "1.  Take the PROPS OFF.\n"
         "2.  Switch on the Solo and the controller, batteries at least half full.\n"
         "3.  Click Install. This %s connects to the controller's Wi-Fi by itself.\n\n"
         "The %s is offline meanwhile. Only one controller may be switched on." % (engine.PC, engine.PC))
DONE = {
    "solo": "Solo-NG is installed on the controller and the Solo.\n\n"
            "Everything starts as a normal Solo. Hold A + B on the controller for 3 seconds to switch to "
            "Solo-NG, and again to go back.\n\n"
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
    f = {n: os.path.join(PAY, n) for n in ("controller.tar.gz", "solo.tar.gz", "cube-info.py",
                                           "full_install.py", "update-opensolo.sh")}
    fw = os.path.join(HERE, "firmware")
    f["3dr-controller.tar.gz"] = os.path.join(fw, "3dr-controller.tar.gz")
    f["md5"] = {}
    for n in ("3dr-solo.tar.gz", "3dr-controller.tar.gz"):
        with open(os.path.join(fw, n + ".md5")) as h:
            f["md5"][n] = h.read().split()[0].lower()
    return f


def version():
    with open(os.path.join(PAY, "VERSION")) as f:
        return f.read().strip()


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def utility():
    """Solo Web Utility's own installer, used as it is."""
    import deploy_to_drone
    deploy_to_drone.EXE_DIR = deploy_to_drone.LOCAL_DIR     # never files that lie next to the exe
    return deploy_to_drone


class Ui(object):
    """What engine.py and link.py see. Called from the worker, hands everything to the window."""
    def __init__(self):
        self.q = queue.Queue()
        self.lines = []
        self.closed = False
        self.new_cube = False

    def step(self, n): self.q.put(("step", n))
    def say(self, text): self.log(text); self.q.put(("say", text))
    def notice(self, text): self.q.put(("notice", text))
    def progress(self, part, text): self.q.put(("progress", part, text))
    def busy(self, on): self.q.put(("busy", on))

    def log(self, text):
        self.lines.append(text)
        self.q.put(("log", text))

    def _wait(self, kind, *a):
        if self.closed:
            return None
        box = queue.Queue()
        self.q.put((kind,) + a + (box,))
        return box.get()

    def ask(self, title, text, buttons):
        a = self._wait("ask", title, text, buttons)
        self.log("%s -> %s" % (title, a))
        return a

    def ask_password(self, title, text):
        return self._wait("password", title, text)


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


class Window(object):
    def __init__(self, root, start):
        self.root, self.start = root, start
        self.ui = Ui()
        self.running = self.no_close = False
        self.box = None
        root.title("Solo-NG Setup " + version())
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        with contextlib.suppress(tk.TclError):
            root.iconbitmap(os.path.join(PAY, "solo-ng.ico"))
        k = 1.0 if MAC else root.winfo_fpixels("1i") / 96.0
        self.k = lambda n: int(n * k)
        wrap = self.k(560)
        st = ttk.Style()
        st.configure("Go.TButton", font=font(12, True), padding=(self.k(18), self.k(7)))
        st.configure("TButton", font=font(10), padding=(self.k(10), self.k(4)))

        main = tk.Frame(root, bg=BG, padx=self.k(28), pady=self.k(20))
        main.pack(fill="both", expand=True)
        tk.Label(main, text="Solo-NG Setup", font=font(20, True), bg=BG, fg=INK).pack(anchor="w")
        self.steps = tk.Frame(main, bg=BG)
        self.marks = []
        for i, s in enumerate(engine.STEPS):
            m = tk.Label(self.steps, text="○", font=font(11, family="Apple Symbols" if MAC else "Segoe UI Symbol"), bg=BG, fg=GREY, width=2)
            t = tk.Label(self.steps, text=s, font=font(11), bg=BG, fg=GREY)
            m.grid(row=i, column=0, sticky="w")
            t.grid(row=i, column=1, sticky="w")
            self.marks.append((m, t))
        self.text = tk.Label(main, text=INTRO, font=font(11), bg=BG, fg=INK, justify="left",
                             wraplength=wrap, anchor="w")
        self.text.pack(fill="x", pady=(self.k(14), self.k(8)))
        self.note = tk.Label(main, font=font(11, True), bg=NOTE, fg=INK, justify="left",
                             wraplength=wrap - self.k(24), anchor="w", padx=self.k(12), pady=self.k(10))
        self.panel = tk.Frame(main, bg=BG)
        self.bar = ttk.Progressbar(main, maximum=100)
        self.what = tk.Label(main, font=font(9), bg=BG, fg=GREY, anchor="w")
        self.bottom = tk.Frame(main, bg=BG)
        self.bottom.pack(side="bottom", fill="x", pady=(self.k(12), 0))
        self.go = ttk.Button(self.bottom, text="Install", style="Go.TButton", command=self.run)
        self.go.pack(side="right")
        self.more = ttk.Button(self.bottom, text="Details", command=self.details)
        self.copy = ttk.Button(self.bottom, text="Copy details", command=self.copy_log)
        self.logbox = tk.Text(main, height=12, font=font(9, family="Menlo" if MAC else "Consolas"), bg="#f5f6f3", fg=INK, relief="flat",
                              state="disabled", wrap="none", width=10)
        root.minsize(self.k(620), self.k(440))
        root.resizable(True, True)
        self.go.focus_set()
        root.bind("<Return>", lambda e: self.go.invoke() if not self.running and self.go.winfo_ismapped() else None)
        self.poll()

    # ---------------------------------------------------------------- buttons
    def run(self):
        self.running = True
        self.go.pack_forget()
        self.steps.pack(anchor="w", pady=(self.k(12), 0), before=self.text)
        self.more.pack(side="left")
        self.note.pack_forget()
        self.set_text("Looking for the controller...")
        self.bar.pack(fill="x", before=self.bottom)
        self.what.pack(fill="x", before=self.bottom)
        self.set_progress(None, "")
        threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        awake(True)
        try:
            self.ui.q.put(("done",) + self.start(self.ui))
        except engine.Stop as e:
            self.ui.log("STOP: %s" % e)
            self.ui.q.put(("failed", str(e)))
        except engine.LinkError as e:
            self.ui.log("connection: %s" % e)
            self.ui.q.put(("failed", "The connection was lost. Move the %s closer, check that everything is on, "
                                     "then click Try again: what is already done is kept." % engine.PC))
        except Exception:
            import traceback
            self.ui.log(traceback.format_exc())
            self.ui.q.put(("failed", "Something unexpected happened. Leave everything switched on and click "
                                     "Try again. If it happens again, send us the details (Copy details)."))
        finally:
            awake(False)

    def close(self):
        if self.no_close:
            self.note.configure(text="Open Solo 4 is being installed. Please wait, and leave everything switched on.")
            self.note.pack(fill="x", after=self.text, pady=self.k(6))
            return
        self.ui.closed = True
        self.answer(None)
        self.root.destroy()

    def details(self):
        if self.logbox.winfo_ismapped():
            self.logbox.pack_forget()
            self.copy.pack_forget()
        else:
            self.logbox.pack(fill="both", expand=True, side="bottom", before=self.bottom, pady=(self.k(8), 0))
            self.copy.pack(side="left", padx=self.k(6))

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("Solo-NG Setup %s\n" % version() + "\n".join(self.ui.lines))

    def answer(self, value):
        box, self.box = self.box, None
        for w in self.panel.winfo_children():
            w.destroy()
        self.panel.pack_forget()
        if box:
            if self.running:
                self.bar.pack(fill="x", before=self.what)
            box.put(value)

    # ---------------------------------------------------------------- messages from the worker
    def set_text(self, text, color=INK):
        self.text.configure(text=text, fg=color)

    def set_progress(self, part, text):
        if part is None:
            if str(self.bar["mode"]) != "indeterminate":
                self.bar.configure(mode="indeterminate")
                self.bar.start(15)
        else:
            if str(self.bar["mode"]) == "indeterminate":
                self.bar.stop()
                self.bar.configure(mode="determinate")
            self.bar["value"] = part * 100
        self.what.configure(text="%s  %d %%" % (text, part * 100) if part is not None and text else text or "")

    def set_step(self, n):
        for i, (m, t) in enumerate(self.marks):
            sym, col = ("✓", GREEN) if i < n else ("●", INK) if i == n else ("○", GREY)
            m.configure(text=sym, fg=col)
            t.configure(fg=INK if i <= n else GREY, font=font(11, i == n))

    def question(self, title, text, box):
        self.answer(None)
        self.box = box
        self.bar.pack_forget()          # it is waiting for the owner, not working
        tk.Label(self.panel, text=title, font=font(13, True), bg=BG, fg=INK).pack(anchor="w")
        tk.Label(self.panel, text=text, font=font(11), bg=BG, fg=INK, justify="left",
                 wraplength=self.k(560)).pack(anchor="w", pady=self.k(6))
        self.panel.pack(fill="x", after=self.text, pady=self.k(6))
        row = tk.Frame(self.panel, bg=BG)
        row.pack(anchor="w", pady=self.k(4))
        self.attention()
        return row

    def attention(self):
        self.root.deiconify()
        self.root.lift()
        self.root.bell()

    def ended(self):
        self.running = self.no_close = False
        self.answer(None)
        self.bar.stop()
        self.bar.pack_forget()
        self.what.pack_forget()
        self.note.pack_forget()
        self.attention()

    def poll(self):
        new = []
        while True:
            try:
                m = self.ui.q.get_nowait()
            except queue.Empty:
                break
            kind, a = m[0], m[1:]
            if kind == "log":
                new.append(a[0])
            elif kind == "say":
                self.set_text(a[0])
            elif kind == "step":
                self.set_step(a[0])
                self.set_progress(None, "")
            elif kind == "progress":
                self.set_progress(*a)
            elif kind == "busy":
                self.no_close = a[0]
            elif kind == "notice":
                if a[0]:
                    self.note.configure(text=a[0])
                    self.note.pack(fill="x", after=self.text, pady=self.k(6))
                    self.attention()
                else:
                    self.note.pack_forget()
            elif kind == "ask":
                title, text, buttons, box = a
                row = self.question(title, text, box)
                for value, label in list(buttons) + [(None, "Stop")]:
                    ttk.Button(row, text=label, command=lambda v=value: self.answer(v)).pack(side="left", padx=(0, self.k(8)))
            elif kind == "password":
                title, text, box = a
                row = self.question(title, text, box)
                e = ttk.Entry(row, show="•", width=28, font=font(11))
                e.pack(side="left", padx=(0, self.k(8)))
                e.focus_set()
                e.bind("<Return>", lambda _: self.answer(e.get()))
                ttk.Button(row, text="OK", command=lambda: self.answer(e.get())).pack(side="left", padx=(0, self.k(8)))
                ttk.Button(row, text="Stop", command=lambda: self.answer(None)).pack(side="left")
            elif kind == "done":
                self.ended()
                self.set_text(a[0])
                self.go.configure(text="Close", command=self.close)
                self.go.pack(side="right")
            elif kind == "failed":
                self.ended()
                self.set_text(a[0], RED)
                self.go.configure(text="Try again", command=self.run)
                self.go.pack(side="right")
        if new:
            self.logbox.configure(state="normal")
            self.logbox.insert("end", "\n".join(new) + "\n")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
        self.root.after(100, self.poll)


_caffeinate = []


def awake(on):
    """Keep the computer from going to sleep in the middle."""
    if MAC:
        import subprocess
        with contextlib.suppress(Exception):
            while _caffeinate:
                _caffeinate.pop().terminate()
            if on:
                _caffeinate.append(subprocess.Popen(["caffeinate", "-ims", "-w", str(os.getpid())]))
        return
    with contextlib.suppress(Exception):
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


def real_setup(ui):
    """Everything on the real devices; returns the closing text."""
    util = utility()
    ui.log("Solo-NG Setup %s, Solo Web Utility %s" % (version(), util.get_installer_version()))

    def deploy(password):
        util.PASSWORD = password
        with contextlib.redirect_stdout(Tell(ui)):
            util.main()
    con = link.SshLink(ui, util.PASSWORD)
    s = engine.Setup(con, ui, payload(), deploy)
    try:
        flies = s.run()
    finally:
        con.close()
    text = DONE[flies]
    if ui.new_cube:
        text += CALIBRATE
    if flies == "camera" and not s.card5:
        text += CARD
    return (text,)


def selftest(out):
    res, ok = [], True
    try:
        import paramiko
        util = utility()
        res.append("version %s, utility %s, paramiko %s" % (version(), util.get_installer_version(), paramiko.__version__))
        if not util.PASSWORD:
            raise ValueError("no factory login")
        p = payload()
        for n in ("3dr-solo.tar.gz", "3dr-controller.tar.gz"):
            if md5(os.path.join(HERE, "firmware", n)) != p["md5"][n]:
                raise ValueError(n + " is damaged")
        missing = [x for x, _ in util.build_app_file_list("/x") if not os.path.isfile(os.path.join(HERE, x))]
        missing += [k for k, v in p.items() if k != "md5" and not os.path.isfile(v)]
        missing += [n for n in util.TREE_DIRS if not os.path.isdir(os.path.join(HERE, n))]
        fw = os.listdir(os.path.join(HERE, "firmware"))
        missing += [c for c in ("CubeSolo", "CubeGreen") if not any(c in n and n.endswith(".apj") for n in fw)]
        if missing:
            raise ValueError("missing: " + ", ".join(missing))
        root = tk.Tk()
        Window(root, lambda ui: ("",))
        root.update()
        root.destroy()
        res.append("OK")
    except Exception as e:
        ok = False
        res.append("FAILED %s: %s" % (type(e).__name__, e))
    with open(out, "w") as f:
        f.write("\n".join(res) + "\n")
    return 0 if ok else 1


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--selftest":
        sys.exit(selftest(sys.argv[2]))
    with contextlib.suppress(Exception):
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    Window(root, real_setup)
    root.mainloop()


if __name__ == "__main__":
    main()
