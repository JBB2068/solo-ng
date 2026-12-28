# The Cockpit's live data and buttons on the controller

`bin/cockpit_server.py` answers the requests of Solo Web Utility's Cockpit page on the controller. It is the second part of step 4 of
moving Solo Web Utility to the controller ([design](https://claude.ai/artifact/T97eqYFeVJnZs2KRYuhysC)). The page stays the same.

```
browser -> web_front (10.1.1.1:80) -> telemetry, buttons  -> cockpit_server (127.0.0.1:8093) -> UDP 10.1.1.10:14560 -> Cube, gimbal
                                                                                             -> TCP 10.1.1.10:5507, UDP 14558 -> shot manager
                                   -> parameters          -> param_server (param-server.md)
                                   -> everything else     -> site-server.md
browser -> cockpit_video (10.1.1.1:8090), cockpit-video.md
```

- **Same code:** `lib/swu/cockpit_mgr.py` is the Utility's own file, unchanged. `set_up()` gives it the Solo's addresses, because it takes
  this controller for the Solo.
- **Moved:** `/api/telemetry`, `/api/action` (flight modes, arm, disarm, GoPro, SIYI camera, Smart Shots), `/api/precland/*`, `/api/camera/check`,
  `/api/follow/location`, `/api/rtk/rtcm`.
- **Smart Shots moved along** instead of later: the same file, the same telemetry, and what is running must be known in one place. The
  shot manager listens on the Wi-Fi: the 3DR app connected this way. If this service stops, the shot manager sees the app leave.
  Solex connected: the shot manager itself turns a second app away, and the Cockpit says so.
- **Also here:** the compass and GPS check (`/api/calib/gps`).
- **Link:** open only while a page asks for telemetry, as before. It closes while the Solo updates the Cube (asked every 3 s).
- **Login:** `site_server`'s. A confirmed login is checked again every 30 s in the background, so no button waits for it. A changed password
  therefore shuts other browsers out of the Cockpit after up to 30 s.
- **Different from before:** Disarm is sent twice, as flight modes always were, because the last hop to the Solo is now the Wi-Fi. Arm and everything else
  is sent once.
- **HDMI overlay:** the service sends the camera's state to `hdmi_osd`. The Utility on the Solo does too, without knowing what was pressed here, so
  `hdmi_osd` leaves its recording state and resolution out for 3 s after one from this controller.
- **Off:** `COCKPIT_SERVER=0` in `openipc.conf` from the next start: the Cockpit then has no data.
  Log with every button press: `/log/solo-openipc/cockpit_server.log`.
- `bin/swu_service.py` is what this service and `param_server.py` share.

## Tests

- `scripts/host/test-cockpit-server.py` (Linux, Python 3 with pymavlink): 24 tests, run with MAVLink 1 and again with MAVLink 2, with a made-up Solo: login, telemetry, Cube, GoPro in the gimbal and
  shot manager.
- 2026-12-16, real Utility 1.3.2 on a PC in a closed-off network: each request sent to both addresses, 61 comparisons of the answer and of what the
  simulated Cube, gimbal and shot manager received. Same, except the second Disarm. GoPro photo and mode gave the same too. The Cockpit page's buttons work in a browser.
- 2026-12-16 on `SoloLink_XXXXXX` (package 20261216-fadf10e), disarmed: starts after the restart, reads the live telemetry and the camera and landing settings. With a
  Utility page open on a PC the service used 11 % of the processor and 13 MB; the whole controller was 49-54 % busy (31 % before the update, no page open). Sticks 49.9 a second,
  longest gap 29 to 67 ms in five runs (62 ms before the update). With a second copy of the service polling as well: 72 % busy, longest gap 30 ms.
- **Not tested on the real Solo yet:** the buttons, Smart Shots, and load with the Cockpit's video open at the same time.
