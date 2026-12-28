#!/usr/bin/env python
# /opt/solo-openipc/bin/screen_page.py  (stock Python 2.7 only)
#
# Full-screen text page on the controller's own screen. Needs the Solo-NG STM32
# firmware (artoo_4.0.0-ng1 or later, build/artoo-fw/): it adds the page to the
# stock updater screens. The stm32 daemon forwards UDP 5019 as-is:
#   "\x03" + text   show the page (title line, then body lines, '\n' separated)
#   "\x04"          clear it (back to the normal screen)
#   "\x05" + text   small tag in the bottom right of the "waiting for Solo" screen
#                   (4.0.0-ng4 or later; boot.sh sends "NG v<RELEASE> <build date>"; at most 23 characters)
# In the title, text before '|' is green. A body line starting with '{' is green,
# '}' orange, '~' gray; otherwise white. At most 8 body lines, 255 bytes in all,
# about 36 characters a line. The firmware drops the page if it is not re-sent
# within 20 s, never shows it while the vehicle is armed, and still passes the
# buttons to Linux (TCP 5016) as usual.
#
# On the stock firmware supported() is False and callers fall back to the top bar.
#
#   screen_page.py "Title|green" "line 1" "{green line" ...   show once
#   screen_page.py --clear
#   screen_page.py --tag "NG v2.0.0 20261219"

import socket
import sys

UPDATER_PORT = 5019
MAX_LEN = 255
MAX_BODY = 8


def stm_version():
    try:
        return open("/STM_VERSION").read().strip()
    except IOError:
        return ""


def supported():
    return "-ng" in stm_version()


def build(title, lines):
    """The page text: title + body lines, trimmed to what the firmware keeps."""
    lines = [l.replace("\n", " ") for l in lines[:MAX_BODY]]
    text = "\n".join([title.replace("\n", " ")] + lines)
    return text[:MAX_LEN]


class Page(object):
    def __init__(self, port=UPDATER_PORT):
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addr = ("127.0.0.1", port)

    def show(self, title, lines):
        try:
            self.udp.sendto("\x03" + build(title, lines), self.addr)
        except socket.error:
            pass

    def tag(self, text):
        try:
            self.udp.sendto("\x05" + text.replace("\n", " ")[:23], self.addr)
        except socket.error:
            pass

    def clear(self):
        try:
            self.udp.sendto("\x04", self.addr)
        except socket.error:
            pass


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--clear":
        Page().clear()
    elif len(sys.argv) > 2 and sys.argv[1] == "--tag":
        Page().tag(sys.argv[2])
    elif len(sys.argv) > 1:
        Page().show(sys.argv[1], sys.argv[2:])
    else:
        print("STM32 firmware %r, text page %s" % (stm_version(), "yes" if supported() else "no"))
