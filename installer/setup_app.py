# setup_app.py   the window of "Solo-NG Setup" for Windows (built by scripts/host/make-setup-exe.py)
# and Mac (scripts/host/make-setup-mac.py).
# One button; the work is done by engine.py in the background, questions show up in the window.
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

import core
import engine

MAC = sys.platform == "darwin"
PAY = os.path.join(core.ROOT, "payload")
GREEN, INK, GREY, RED, BG, NOTE = "#3f8a00", "#1c1f1a", "#6b7066", "#b3261e", "#ffffff", "#fff4d6"
# fonts: text, bold, symbols, fixed width; a Mac counts 72 points to the inch, not 96
FONT, BOLD, SYMBOL, FIXED = (("Helvetica Neue", "Helvetica Neue Medium", "Helvetica Neue", "Menlo") if MAC else
                             ("Segoe UI", "Segoe UI Semibold", "Segoe UI Symbol", "Consolas"))


def pt(n):
    return int(round(n * 4 / 3.0)) if MAC else n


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


class Window(object):
    def __init__(self, root, start):
        self.root, self.start = root, start
        self.ui = Ui()
        self.running = self.no_close = False
        self.box = self.result = None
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
        self.text = tk.Label(main, text=core.INTRO % engine.WORDS, font=(FONT, pt(11)), bg=BG, fg=INK, justify="left",
                             wraplength=wrap, anchor="w")
        self.text.pack(fill="x", pady=(self.k(14), self.k(8)))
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
        self.copy = ttk.Button(self.bottom, text="Copy details", command=self.copy_log)
        self.logbox = tk.Text(main, height=12, font=(FIXED, pt(9)), bg="#f5f6f3", fg=INK, relief="flat",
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
            self.ui.q.put(core.work(self.ui, self.start))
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
            elif kind == "done":
                self.ended()
                self.result = m
                self.set_text(a[0])
                self.go.configure(text="Close", command=self.close)
                self.go.pack(side="right")
            elif kind == "failed":
                self.ended()
                self.result = m
                self.set_text(a[0], RED)
                self.go.configure(text="Try again", command=self.run)
                self.go.pack(side="right")
        if new:
            self.logbox.configure(state="normal")
            self.logbox.insert("end", "\n".join(new) + "\n")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")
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
        if old:                  # the only question there is
            w.ui.ask = lambda title, text, buttons: "yes" if title == "Update to Open Solo 4?" else None
        root.update()
        if ports:
            w.run()
            while not w.result:
                root.update()
                time.sleep(0.02)
            res += w.ui.lines
            if w.result != ("done", core.DONE["solo"] + (core.CALIBRATE if old else "")):
                raise ValueError("%s: %s" % w.result)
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
    Window(root, core.real_setup)
    root.mainloop()


if __name__ == "__main__":
    main()
