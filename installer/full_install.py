#!/usr/bin/env python
# full_install.py green|solo   (runs on the Solo, Python 2.7; started by the Solo-NG setup)
# Runs Solo Web Utility's own Full Install (flash_mgr.py, already put in place by its
# installer) without its web page: the same start_flash() call the page's button makes, with
# all its checks. It runs detached with its output in a file, so a lost Wi-Fi connection can't
# stop it in the middle of writing the Cube; the setup window only follows that file.
# flash_mgr prints its own log; this adds PROGRESS lines and, as the last line, FAILED <why> or
# FULL INSTALL STARTED (the Solo and the controller restart a few seconds later).
import os
import sys
import time


def text(x):
    return x if isinstance(x, str) else x.encode("utf-8", "replace")


def main():
    app = "/log/SoloWebUtility2"
    if not os.path.isdir(app):
        app = "/home/root/SoloWebUtility2"
    os.chdir(app)
    sys.path.insert(0, app)
    import flash_mgr
    engine = flash_mgr.flash_engine
    ok, msg = engine.start_flash(sys.argv[1], "full")
    if not ok:
        return "FAILED " + text(msg)
    shown = None
    while True:
        s = engine.get_state()
        now = (s["progress"], s["current_stage"])
        if now != shown:
            shown = now
            print("PROGRESS %d %s" % (now[0], text(now[1])))
        sys.stdout.flush()
        if s["status"] in ("success", "error") and not s["is_flashing"]:
            break
        time.sleep(1)
    time.sleep(0.5)          # its last log lines
    return "FULL INSTALL STARTED" if s["status"] == "success" else "FAILED " + text(s["current_stage"])


try:
    end = main()
except Exception as e:
    end = "FAILED %s: %s" % (type(e).__name__, e)
print(end.replace("\n", " "))
sys.stdout.flush()
