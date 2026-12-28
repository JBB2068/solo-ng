# setup_app.py   the window of "Solo-NG Setup" for Windows (built by scripts/host/make-setup-exe.py)
# and Mac (scripts/host/make-setup-mac.py).
# Tick boxes for what to install and one button; the work is done by engine.py in the background, questions show up in the window.
#   --selftest FILE          check that everything is inside, write the result to FILE, quit
#   --selftest FILE C S      and run the whole setup against fake-devices.py on ports C and S of this computer
#   --selftest FILE C S old  the same with devices that need the Open Solo update (fake-devices.py --old)
import contextlib
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

import camera
import core
import engine

MAC = sys.platform == "darwin"
PAY = os.path.join(core.ROOT, "payload")
GREEN, INK, GREY, RED, BG, NOTE = "#3f8a00", "#1c1f1a", "#6b7066", "#b3261e", "#ffffff", "#fff4d6"
# fonts: text, bold, symbols, fixed width; a Mac counts 72 points to the inch, not 96
FONT, BOLD, SYMBOL, FIXED = (("Helvetica Neue", "Helvetica Neue Medium", "Helvetica Neue", "Menlo") if MAC else
                             ("Segoe UI", "Segoe UI Semibold", "Segoe UI Symbol", "Consolas"))


# The tick boxes of the first page: engine.picked() turns them into what the setup does.
PICKS = [
    ("solo", "Controller: fly the 3DR Solo",
     "A normal Solo controller with the Solo-NG extras. Also checks the Solo, if it is on."),
    ("openipc", "Controller: OpenIPC camera ground station",
     "Needs the 5 GHz card (WLE200NX). With the Solo ticked too, the controller asks at power-on which one to use."),
    ("camera", "Camera: OpenIPC firmware",
     "For %s. Needs Ethernet from the camera to your router. Replaces everything on the camera; a copy is saved "
     "on this computer first. Ticked alone, the controller's software stays as it is."
     % "; ".join("%s (%s)" % c for c in engine.CHIPS)),
]


def pt(n):
    return int(round(n * 4 / 3.0)) if MAC else n


class Ui(object):
    """What engine.py and link.py see. Called from the worker, hands everything to the window."""
    def __init__(self):
        self.q = queue.Queue()
        self.lines = []
        self.file = None            # the log on disk, see keep_log
        self.closed = False
        self.new_cube = False
        self.page = None            # opens the controller's page, set by core.py at the end

    def step(self, n): self.q.put(("step", n))
    def say(self, text): self.log(text); self.q.put(("say", text))
    def notice(self, text): self.q.put(("notice", text))
    def progress(self, part, text): self.q.put(("progress", part, text))
    def busy(self, on): self.q.put(("busy", on))

    def log(self, text):
        self.lines.append(text)
        self.write(text)
        self.q.put(("log", text))

    def keep_log(self):
        """Also keep the details in a file, so they can still be read after the window is closed."""
        with contextlib.suppress(OSError):
            folder = os.path.join(os.path.dirname(camera.cache_dir()), "logs")
            os.makedirs(folder, exist_ok=True)
            self.file = open(os.path.join(folder, time.strftime("setup-%Y%m%d-%H%M%S.log")), "a", encoding="utf-8",
                             errors="replace")
            self.write("Solo-NG Setup %s" % core.version())

    def write(self, text):
        if self.file:
            with contextlib.suppress(OSError, ValueError):
                self.file.write("%s  %s\n" % (time.strftime("%H:%M:%S"), text))
                self.file.flush()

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

    def terminal(self, title, text, term):
        """The camera's SSH window (camera.Terminal) until it is set up. See Shell."""
        gone = threading.Event()
        self.q.put(("terminal", title, text, term, gone))
        how = term.wait(lambda: gone.is_set() or self.closed)
        self.q.put(("terminal-end", None))
        return how


class Shell(object):
    """The window for it: what the owner types goes to the camera, key by key."""
    def __init__(self, win, title, text, term, gone):
        self.term, self.gone, self.shown = term, gone, None
        self.top = top = tk.Toplevel(win.root)
        top.title("%s  -  SSH root@%s" % (title, term.ip))
        top.configure(bg=BG)
        top.protocol("WM_DELETE_WINDOW", self.stop)
        tk.Label(top, text=title, font=(BOLD, pt(13)), bg=BG, fg=INK).pack(anchor="w", padx=win.k(16), pady=(win.k(12), 0))
        tk.Label(top, text=text, font=(FONT, pt(11)), bg=BG, fg=INK, justify="left",
                 wraplength=win.k(700)).pack(anchor="w", padx=win.k(16), pady=win.k(8))
        row = tk.Frame(top, bg=BG)
        row.pack(side="bottom", fill="x", padx=win.k(16), pady=win.k(10))
        ttk.Button(row, text="Stop", command=self.stop).pack(side="right")
        tk.Label(row, text="Click in the black window to type. Enter sends the line.", font=(FONT, pt(10)), bg=BG,
                 fg=GREY).pack(side="left")
        box = tk.Frame(top, bg=BG)
        box.pack(fill="both", expand=True, padx=win.k(16))
        bar = ttk.Scrollbar(box)
        bar.pack(side="right", fill="y")
        self.box = tk.Text(box, width=84, height=20, font=(FIXED, pt(11)), bg="#101410", fg="#e8ece4",
                           insertbackground="#8fd14f", insertwidth=3, wrap="char", yscrollcommand=bar.set)
        self.box.pack(side="left", fill="both", expand=True)
        bar.configure(command=self.box.yview)
        self.box.bind("<Key>", self.key)
        self.box.bind("<<Paste>>", self.paste)
        top.transient(win.root)
        top.lift()
        self.box.focus_force()
        self.draw()

    def key(self, e):
        if e.keysym in ("Prior", "Next", "Up", "Down"):
            return None                     # scrolls
        if e.char == "\x03" and self.box.tag_ranges("sel"):
            return None                     # copies
        if e.char == "\x16":
            return self.paste()
        if e.keysym in ("Return", "KP_Enter"):
            self.term.send("\r")
        elif e.keysym == "BackSpace":
            self.term.send("\x7f")
        elif e.char:
            self.term.send(e.char)
        return "break"

    def paste(self, _=None):
        with contextlib.suppress(tk.TclError):
            self.term.send(self.top.clipboard_get().strip("\r\n").replace("\r\n", "\r").replace("\n", "\r"))
        return "break"

    def draw(self):
        text = self.term.text
        if text != self.shown:
            self.shown = text
            self.box.delete("1.0", "end")
            self.box.insert("1.0", text)
            self.box.mark_set("insert", "end-1c")
            self.box.see("end")

    def stop(self):
        self.gone.set()

    def close(self):
        self.top.destroy()


class Window(object):
    def __init__(self, root, start):
        self.root, self.start = root, start
        self.ui = Ui()
        self.running = self.no_close = False
        self.box = self.result = self.shell = None
        root.title("Solo-NG Setup " + core.version())
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        with contextlib.suppress(tk.TclError):
            root.iconbitmap(os.path.join(PAY, "solo-ng.ico"))
        k = 1.0 if MAC else root.winfo_fpixels("1i") / 96.0
        self.k = lambda n: int(n * k)
        wrap = self.k(560)
        st = ttk.Style()
        st.configure("Go.TButton", font=(BOLD, pt(12)), padding=(self.k(18), self.k(7)))
        st.configure("TButton", font=(FONT, pt(10)), padding=(self.k(10), self.k(4)))

        main = tk.Frame(root, bg=BG, padx=self.k(28), pady=self.k(20))
        main.pack(fill="both", expand=True)
        tk.Label(main, text="Solo-NG Setup", font=(BOLD, pt(20)), bg=BG, fg=INK).pack(anchor="w")
        self.steps = tk.Frame(main, bg=BG)
        self.marks = []
        for i, s in enumerate(engine.STEPS):
            m = tk.Label(self.steps, text="○", font=(SYMBOL, pt(11)), bg=BG, fg=GREY, width=2)
            t = tk.Label(self.steps, text=s, font=(FONT, pt(11)), bg=BG, fg=GREY)
            m.grid(row=i, column=0, sticky="w")
            t.grid(row=i, column=1, sticky="w")
            self.marks.append((m, t))
        self.text = tk.Label(main, text=core.PICK, font=(FONT, pt(11)), bg=BG, fg=INK, justify="left",
                             wraplength=wrap, anchor="w")
        self.text.pack(fill="x", pady=(self.k(14), self.k(8)))
        self.first = tk.Frame(main, bg=BG)             # the tick boxes, gone while it is working
        self.picks = {}
        for name, label, about in PICKS:
            v = self.picks[name] = tk.BooleanVar(root, False)
            tk.Checkbutton(self.first, text=label, variable=v, command=self.picked, font=(BOLD, pt(11)), bg=BG, fg=INK,
                           activebackground=BG, selectcolor=BG, anchor="w", highlightthickness=0
                           ).pack(fill="x")
            tk.Label(self.first, text=about, font=(FONT, pt(9)), bg=BG, fg=GREY, justify="left", anchor="w",
                     wraplength=wrap - self.k(26)).pack(fill="x", padx=(self.k(26), 0), pady=(0, self.k(8)))
        tk.Label(self.first, text=core.PREPARE % engine.WORDS, font=(FONT, pt(10)), bg=BG, fg=INK, justify="left",
                 anchor="w", wraplength=wrap).pack(fill="x", pady=(self.k(6), 0))
        self.first.pack(fill="x")
        self.note = tk.Label(main, font=(BOLD, pt(11)), bg=NOTE, fg=INK, justify="left",
                             wraplength=wrap - self.k(24), anchor="w", padx=self.k(12), pady=self.k(10))
        self.panel = tk.Frame(main, bg=BG)
        self.bar = ttk.Progressbar(main, maximum=100)
        self.what = tk.Label(main, font=(FONT, pt(9)), bg=BG, fg=GREY, anchor="w")
        self.bottom = tk.Frame(main, bg=BG)
        self.bottom.pack(side="bottom", fill="x", pady=(self.k(12), 0))
        self.go = ttk.Button(self.bottom, text="Install", style="Go.TButton", command=self.run)
        self.go.pack(side="right")
        self.more = ttk.Button(self.bottom, text="Details", command=self.details)
        self.web = ttk.Button(self.bottom, text="Open the controller's page", command=self.open_web)
        self.copy = ttk.Button(self.bottom, text="Copy details", command=self.copy_log)
        self.logbox = tk.Text(main, height=12, font=(FIXED, pt(9)), bg="#f5f6f3", fg=INK, relief="flat",
                              state="disabled", wrap="none", width=10)
        root.minsize(self.k(620), self.k(440))
        root.resizable(True, True)
        self.picked()
        root.bind("<Return>", lambda e: self.go.invoke() if not self.running and self.go.winfo_ismapped() else None)
        self.poll()

    # ---------------------------------------------------------------- buttons
    def picked(self):
        """Install only works with something ticked."""
        self.ui.mode, self.ui.camera = engine.picked(*[self.picks[p[0]].get() for p in PICKS])
        self.go.state(["!disabled" if self.ui.mode else "disabled"])

    def run(self):
        self.picked()
        if not self.ui.mode:
            return
        self.skipped = engine.unused(self.ui.mode, self.ui.camera)
        self.set_step(-1)
        self.first.pack_forget()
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
            self.ui.q.put(core.work(self.ui, self.start))
        finally:
            awake(False)

    def close(self):
        if self.no_close:
            self.note.configure(text="New firmware is being written. Please wait, and leave everything switched on.")
            self.note.pack(fill="x", after=self.text, pady=self.k(6))
            return
        self.ui.closed = True
        self.answer(None)
        self.root.destroy()

    def open_web(self):
        """10.1.1.1 in the normal browser; in the background, because it may have to change the Wi-Fi first."""
        self.web.state(["disabled"])

        def go():
            try:
                ok = self.ui.page()
            except Exception as e:
                self.ui.log("page: %s" % e)
                ok = False
            self.ui.q.put(("web", ok))
        threading.Thread(target=go, daemon=True).start()

    def details(self):
        if self.logbox.winfo_ismapped():
            self.logbox.pack_forget()
            self.copy.pack_forget()
        else:
            self.logbox.pack(fill="both", expand=True, side="bottom", before=self.bottom, pady=(self.k(8), 0))
            self.copy.pack(side="left", padx=self.k(6))

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("Solo-NG Setup %s\n" % core.version() + "\n".join(self.ui.lines))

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
            if i in self.skipped:
                m.configure(text="–", fg=GREY)
                t.configure(fg=GREY, font=(FONT, pt(11)))
                continue
            sym, col = ("✓", GREEN) if i < n else ("●", INK) if i == n else ("○", GREY)
            m.configure(text=sym, fg=col)
            t.configure(fg=INK if i <= n else GREY, font=(BOLD if i == n else FONT, pt(11)))

    def question(self, title, text, box):
        self.answer(None)
        self.box = box
        self.bar.pack_forget()          # it is waiting for the owner, not working
        tk.Label(self.panel, text=title, font=(BOLD, pt(13)), bg=BG, fg=INK).pack(anchor="w")
        tk.Label(self.panel, text=text, font=(FONT, pt(11)), bg=BG, fg=INK, justify="left",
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
                e = ttk.Entry(row, show="•", width=28, font=(FONT, pt(11)))
                e.pack(side="left", padx=(0, self.k(8)))
                e.focus_set()
                e.bind("<Return>", lambda _: self.answer(e.get()))
                ttk.Button(row, text="OK", command=lambda: self.answer(e.get())).pack(side="left", padx=(0, self.k(8)))
                ttk.Button(row, text="Stop", command=lambda: self.answer(None)).pack(side="left")
            elif kind == "terminal":
                self.attention()
                self.bar.pack_forget()
                self.shell = Shell(self, *a)
            elif kind == "terminal-end":
                if self.shell:
                    self.shell.close()
                self.shell = None
                self.bar.pack(fill="x", before=self.what)
            elif kind == "done":
                self.ui.write("LAST PAGE, done: " + a[0])
                self.ended()
                self.result = m
                self.set_text(a[0])
                self.go.configure(text="Close", command=self.close)
                self.go.pack(side="right")
                if self.ui.page:
                    self.web.pack(side="right", padx=self.k(8))
            elif kind == "web":
                self.web.state(["!disabled"])
                self.note.configure(text=core.NO_PAGE % engine.WORDS)
                if a[0]:
                    self.note.pack_forget()
                else:
                    self.note.pack(fill="x", after=self.text, pady=self.k(6))
            elif kind == "failed":
                self.ui.write("LAST PAGE, failed: " + a[0])
                self.ended()
                self.result = m
                self.set_text(a[0], RED)
                self.first.pack(fill="x", after=self.text)       # the choice can be changed before another try
                self.go.configure(text="Try again", command=self.run)
                self.go.pack(side="right")
        if new:
            self.logbox.configure(state="normal")
            self.logbox.insert("end", "\n".join(new) + "\n")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
        if self.shell:
            self.shell.draw()
        self.root.after(100, self.poll)


def awake(on, held=[]):
    """Keep the computer from going to sleep in the middle."""
    with contextlib.suppress(Exception):
        if MAC:
            if on and not held:
                held.append(subprocess.Popen(["/usr/bin/caffeinate", "-di", "-w", str(os.getpid())]))
            elif not on and held:
                held.pop().terminate()
            return
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


def pretend(ui, ports):
    """The real setup, but with fake-devices.py on this computer instead of the Wi-Fi."""
    import link
    link.HOST.update(controller="127.0.0.1", solo="127.0.0.1")
    link.PORT.update(controller=int(ports[0]), solo=int(ports[1]))

    class Wifi(object):
        def join(self, ssid=None, factory=False): return link.port_open("127.0.0.1", link.PORT["controller"])
        def restore(self): pass
    return core.real_setup(ui, Wifi())


def selftest(out, *ports):
    res, ok = [], True
    try:
        res.append(core.check())
        root = tk.Tk()
        w = Window(root, lambda ui: pretend(ui, ports))
        old = ports[2:] == ("old",)
        answers = {}
        w.picks["solo"].set(True)
        if old:
            answers["Update to Open Solo 4?"] = "yes"
        w.ui.ask = lambda title, text, buttons: answers.get(title)
        root.update()
        if ports:
            w.run()
            while not w.result:
                root.update()
                time.sleep(0.02)
            res += w.ui.lines
            if w.result != ("done", core.DONE["solo"] + (core.CALIBRATE if old else "")):
                raise ValueError("%s: %s" % w.result)
            if not w.web.winfo_manager():
                raise ValueError("no button for the controller's page")
            res.append("whole setup done")
        root.destroy()
        res.append("OK")
    except Exception as e:
        ok = False
        res.append("FAILED %s: %s" % (type(e).__name__, e))
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(res) + "\n")
    return 0 if ok else 1


def main():
    if len(sys.argv) in (3, 5, 6) and sys.argv[1] == "--selftest":
        sys.exit(selftest(*sys.argv[2:]))
    with contextlib.suppress(Exception):
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    Window(root, core.real_setup).ui.keep_log()
    root.mainloop()


if __name__ == "__main__":
    main()
