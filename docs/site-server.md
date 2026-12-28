# The website on the controller

Since 2026-12-17 the whole website is at `http://10.1.1.1/`. On the Solo only the parts stay that Jon chose, or that can't work elsewhere.

| Runs on | Parts |
|---|---|
| Controller | pages and login (`bin/site_server.py`, 127.0.0.1:8094), Controller Setup, parameters, presets, reset to defaults and calibration (`param_server.py`), Cockpit, GPS check (`cockpit_server.py`), video (`cockpit_video`) |
| Solo (`package/drone/solo_web_app.py`, port 80) | firmware updates (Cube, gimbal, both computers, recovery partition), the Solo's logs and log viewer, the Solo's Wi-Fi settings, pairing |

`web_front` decides by the address asked for (`goes_to()` in `web_front.c`). Nothing falls back to the Solo any more.

- **Login:** one, on the controller: the Utility's own `auth.py`, data in `/log/solo-openipc/site/`. The other services and the Solo's part
  ask `GET /api/site/login`. The first time, a password that was set on the Solo is taken over over ssh (marker `taken-over`).
- **Forgotten password:** delete `/log/solo-openipc/site/auth.json` on the controller and restart it: the factory password counts again.
- **One job at a time:** the controller refuses Cube jobs while the Solo updates (`/api/busy`), and the Solo refuses updates while the
  controller has a Cube job (`/api/cube/busy`).
- **Full Install** erases the controller. `package/drone/controller_keep.py` first saves the controller's programs, settings and keys on the Solo
  (`own-package.sh`, kept in `/log/solo-ng-keep`). If that fails, the install is refused and nothing was changed. When the controller is back
  with new Open Solo, the Solo puts them back (`put-back.sh`), restarts the controller and deletes the copy.
- **Solo off:** the pages still open; the parameter list is shown as last read.

## Order of installing

Controller first, then the Solo's part from `http://10.1.1.1/controller`. With the new controller and the old Utility on the Solo, firmware, logs,
Wi-Fi and pairing don't accept the new login until the Solo's part is updated.

## Tests (PC, cut off from every network)

`scripts/host/test-site.py` 16, `test-param-server.py` 25, `test-cockpit-server.py` 24, `test-drone-package.py` 10, `build/web_front` 18, `test-package-pc.sh`
72 ok / 2 skipped. Every tab opened in a browser against a made-up Solo. All new Python files compile on the controller's Python 2.7.
Installed on `SoloLink_XXXXXX` on 2026-12-17: programs run and pages answer. **Not tried there yet:** login and the tabs by hand, calibration, the Full Install return.
