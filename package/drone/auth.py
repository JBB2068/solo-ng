# The login on the Solo: there is none of its own. The controller has the password (bin/site_server.py) and
# is asked if a login is good. The password file of the whole Utility, auth.json, stays here unused.
import json
import os
import socket
import time

try:
    from http.client import HTTPConnection, HTTPException
except ImportError:
    from httplib import HTTPConnection, HTTPException

CONTROLLER = os.environ.get("SOLO_PART_CONTROLLER", "10.1.1.1:80")      # the PC tests have it elsewhere
KEEP_S = 3.0            # the page asks for progress every second or so
_yes = {}               # token -> when the controller last said yes


class NoLogin(Exception):
    pass


class ControllerAway(Exception):
    pass


def ask(token):
    """Returns what the controller is doing with the Cube (text) or None. Raises NoLogin / ControllerAway.
    This address is answered by the controller only: web_front never passes it on to the Solo."""
    if not token or len(token) > 200 or not all(c.isalnum() or c in "-_.~+/=" for c in token):
        raise NoLogin()
    host, port = CONTROLLER.split(":")
    c = HTTPConnection(host, int(port), timeout=5)
    try:
        c.request("GET", "/api/site/login", headers={"X-Auth-Token": str(token)})
        r = c.getresponse()
        d = json.loads(r.read().decode("utf-8")) if r.status == 200 else {}
    except (HTTPException, socket.error, ValueError):
        if 0 <= time.time() - _yes.get(token, 0) < KEEP_S:
            return None
        raise ControllerAway()
    finally:
        c.close()
    if d.get("authenticated") is not True:
        _yes.pop(token, None)
        raise NoLogin()
    if len(_yes) > 50:
        _yes.clear()
    _yes[token] = time.time()
    return d.get("busy")
