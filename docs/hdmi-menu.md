# HDMI settings menu

A settings menu drawn over the HDMI video in Solo-NG mode, worked with the right stick and the A / B buttons. It
changes the controller's settings, the Solo's air-side settings (over the radio link) and the vehicle's ArduPilot
parameters, without the phone page or settings mode.

![ArduPilot parameters page](images/hdmi-menu-params.png)

More previews: `python3 scripts/host/hdmi-menu-preview.py OUTDIR` in WSL (main, OSD look, Solo and parameters pages
over the demo OSD).

## Using it

| | |
|---|---|
| **Preset 1 long hold** (~3 s) | open / close (only while the vehicle is disarmed); a click also closes it. A click or a 1.7-2.7 s hold of Preset 1 / 2 is the gimbal preset (go to / save), as on the stock Solo (Jon, 2026-12-08) |
| Right stick up / down | move between rows (held: repeats) |
| Right stick left / right | change the value on the row; on a page or action row: right = open, left = back |
| **A** click | open a page, run an action, or next value |
| **B** click | back; on the first page: close. With unsaved changes the first B warns, the second drops them |
| **Pause** click | Save, on every page that has a Save row (Jon, 2026-12-08); elsewhere "Nothing to save on this page" |

Rows: a changed value shows amber until it is saved, read-only rows are grey, `<  >` arrows mark the value the stick
changes. The status line under the rows says what happened ("Saved on the Solo: next Solo-NG start", "Vehicle not
answering", ...).

## Safety (the stick link is never paused)

The menu lives in `rc_bridge.py`'s main loop as a few flags; `bin/menu.py` only draws and edits. The bridge:

- opens the menu only while the vehicle is (last known) **disarmed**. Armed: the top bar shows `ARMED: no menu`.
- keeps sending `RC_CHANNELS_OVERRIDE` at full rate while the menu is open, with **roll and pitch held at 1500** so
  menu navigation never reaches the vehicle. Throttle, yaw and the other channels pass through unchanged.
- closes the menu at once when: the vehicle arms (first armed HEARTBEAT), the **left stick** (throttle or yaw) moves
  more than 250 µs, **Fly or Home** is pressed (they then act as usual), settings mode starts, `menu.py` stops
  answering for 4 s, or after `MENU_IDLE_S` (120 s) without input.
- A, B and Pause do menu work instead of their flight modes while it is open (Pause = Save; the menu is only open
  while disarmed, and arming closes it); the camera button does nothing.

Saving buttons or screen sleep restarts the bridge (`settings-mode.sh apply`, which itself refuses while armed), like the
phone page's Save; the menu closes with it.

## Pages

| Page | What | Takes effect |
|---|---|---|
| Video link | Latency / range step (the phone page's slider: Solo part first over the radio, then the controller's `FEC_START` / `FEC_LEVELS`), adaptive FEC on/off; channel, bandwidth, link ID shown read-only | next Solo-NG start |
| Solo (air side) | video on/off, bitrate, keyframe interval, starting FEC k/n, radio rate, TX power, video send buffer, Solo CPU temperature | next Solo-NG start (written to the Solo's `etc/air.conf`) |
| OSD look | units, distance / speed / temperature unit, text size, panel colour, opacity | at once (hdmi_osd re-reads `openipc.conf` within 1 s) |
| Flight mode buttons | A, B, Pause, Home x click / short hold / long hold: an ArduCopter mode (not Land) or a mode slot. Fly is fixed: click Loiter, hold arm / take off / land (Jon, 2026-12-08) | Save restarts the bridge |
| Controller | vehicle at power-on, screen sleep; Use Browser Setup (video pauses, the SoloLink Wi-Fi comes back for http://10.1.1.1/); switch to Solo (stock), the same as holding A + B | vehicle: next power-on |
| ArduPilot parameters | common parameters with friendly units and steps (RTL altitude and speed, loiter speed, climb / descent rate, lean angle, fence, link-loss action, `RC_OVERRIDE_TIME`, battery failsafe), and **All parameters**: the whole table by prefix (`ATC`, `BATT`, ...) | Save to vehicle |
| Status | video signal, FEC / lost, Solo and controller CPU temperature, channel, sticks | |

Channel, link ID and keys are not editable here: both ends must change together and a mistake drops the link, so they
stay on the phone page (Solo mode or settings mode). With the camera vehicle (`VEHICLE=camera`) the Solo page is
replaced by **Camera (air side)**: the OpenIPC camera's resolution, frame rate, bitrate, keyframes, mirror / flip, TX
power and MCS, read and written over the IP tunnel. See `camera-settings.md`.

## ArduPilot parameters

The same approach as SoloWebUtility2's `param_mgr.py`, driven by the menu loop instead of blocking:

- **Read the table over MAVFTP first** (Jon, 2026-12-08): `ResetSessions`, `OpenFileRO @PARAM/param.pck`, then
  `ReadFile` 239 bytes at a time (0.7 s per try, 6 tries), decoded as SoloWebUtility2's `decode_param_pck`. ArduPilot
  4.1+ has it; a few seconds for the whole table. Both the common page and All parameters use it (the common page
  re-reads after 5 min). No MAVFTP answer after ~4 s: the common page reads its rows by name, All parameters falls back
  to the stream below. `PARAM_FTP=0` in `openipc.conf` skips MAVFTP.
- **Without MAVFTP:** `PARAM_REQUEST_LIST`, resent every 4 s until something arrives (12 s: "Vehicle not answering").
  The stream is over after 1.5 s without a `PARAM_VALUE`. Missing indices are then asked with `PARAM_REQUEST_READ` by
  index in batches that shrink each pass (20, 10, 5, 2, 1), paced 10 ms apart, each batch waiting for 0.7 s of quiet;
  after 5 passes only while a pass still made progress (at most 12). `param_index` 65535 (a reply to a SET) doesn't
  count towards the table. The common-parameters page reads its names with `PARAM_REQUEST_READ` by name.
- **Write:** `PARAM_SET` with the parameter's own type, then wait for the vehicle's `PARAM_VALUE` echo (0.6 s, 3 tries).
  The same value (within 0.01, or 0.1 %) confirms it; another value means ArduPilot refused or clamped it, and the row
  stays amber with the failure in the status line. `*_ENABLE`, `*_TYPE` and `BATT_MONITOR` are written first, because
  their sub-parameters only exist once the feature is on.
- **Renamed parameters:** ArduCopter 4.7 renamed some and moved them to SI units (`RTL_ALT_M` m was `RTL_ALT` cm,
  `LAND_SPD_MS` m/s was `LAND_SPEED` cm/s (both added 2026-12-08: Jon saw RTL altitude not read), `WP_SPD` m/s was `WPNAV_SPEED` cm/s,
  `ATC_ANGLE_MAX` deg was `ANGLE_MAX` cdeg, ...). The common page uses the 4.7 name if the vehicle has it, else the old
  name with the value scaled (SoloWebUtility2's `PARAM_ALIASES_PRE_4_7`).
- **MAVLink 2:** the parameter messages go out as MAVLink 2 (the Solo-NG link is protocol-blind wfb-ng end to end), and
  replies are read as v1 or v2. Only the stock controller screen needs v1, and `rc_bridge.py` already converts for it.
  The Solo's own settings commands stay v1 (its `mav_serial.py` reads both).
- Target: system `TARGET_SYSID`, component `TARGET_COMPID` (1, the autopilot). Values aren't written while the vehicle
  is armed because the menu can't be open then.

## How it fits together

```
STM32 sticks/buttons -> stm32 daemon -> rc_bridge.py --"stick r p t y", "btn id ev", "open", "close why"--> menu.py
                                            ^   (UDP 127.0.0.1:MENU_PORT 14670)                               |
                                            +--------- "alive", "close", "switch" (MENU_CTL_PORT 14671) -------+
wfb_rx telemetry -> rc_bridge.py -- copy of the downlink MAVLink (MENU_MAV_PORT 14672) ---------------------> menu.py
menu.py -- "MENU" text (OSD_EXTRAS_PORT 14591) --> hdmi_osd: centred panel over the OSD
menu.py -- MAVLink (MAV_UPLINK_PORT 14560 -> wfb_tx) --> Solo mav_serial.py (Solo settings) / ArduPilot (parameters)
menu.py -> web/settings_server.py validate() + write_conf() -> etc/openipc.conf (same whitelist as the phone page)
```

- **Drawing (`build/hdmi_osd`):** `menu.py` sends the whole visible page as one text datagram on every change and once a
  second (`MENU`, `T` title, `R` rows with flags, `S` status, `H` hint; see `menu_feed` in `hdmi_osd.c`). hdmi_osd draws
  it last, in the middle of the screen, scaled with `OSD_TEXT_SIZE`, hides the reticle and the message bar under it,
  and raises the plane opacity to 92 % while it shows (the video stays visible at the edges). It hides the menu by
  itself 3 s after the last message, so a stopped `menu.py` can't leave it on screen. Needs `OSD=1` and
  `OSD_STYLE=panels` (the default); the classic Python OSD has no menu.
- **The Solo's settings over the radio:** `COMMAND_LONG` to component 191 (the Solo's `mav_serial.py`, not passed to
  the Pixhawk). `MAV_CMD_USER_4` (31013) asks for all values: the Solo answers `NAMED_VALUE_INT` `AIR1`..`AIR7`, then
  `COMMAND_ACK`. `MAV_CMD_USER_3` (31012) sets one: param1 = number, param2 = value; checked with `air_ctl.py`'s
  whitelist and written to `etc/air.conf` (backup `air.conf.bak-web`); ACK 0 saved, 1 armed, 2 bad value, 3 unknown,
  4 write failed. Numbers: 1 `VIDEO`, 2 `VIDEO_BITRATE`, 3 `VIDEO_GOP`, 4 `INJECT_RATE` (0 = driver default),
  5 `TXPOWER_MBM` (-1 = driver default), 6 `VIDEO_FEC` (k * 100 + n), 7 `VIDEO_TX_RCVBUF`. One at a time, 1 s per try,
  3 tries. A hand-set Solo radio / video value sets the controller's `LINK_PROFILE` to "" (custom), as on the phone page.

## Settings (`etc/openipc.conf`)

| Key | Default | |
|---|---|---|
| `MENU` | 1 | 0 = no menu (bridge ignores the button, `menu.py` not started) |
| `MENU_BUTTON` | preset1 | `preset1`, `preset2` or `camera`: a long hold (~3 s) opens / closes |
| `MENU_IDLE_S` | 120 | closes after this long without input |
| `MENU_INVERT_Y` | 0 | 1 if stick forward moves the selection down |
| `MENU_PORT`, `MENU_CTL_PORT`, `MENU_MAV_PORT` | 14670, 14671, 14672 | local UDP ports |

## Files

| File | Role |
|---|---|
| `bin/menu.py` | the menu: pages, values, saving, Solo and ArduPilot messages (Python 2.7; also runs under 3 for previews) |
| `bin/rc_bridge.py` | open / close, safety, roll / pitch hold, forwards sticks, buttons and the downlink |
| `build/hdmi_osd/hdmi_osd.c` | draws the `MENU` text (`--menu-file` for previews) |
| `start-rc.sh`, `stop-rc.sh` | start / stop `menu.py` with the bridge (restart loop, log `menu.log`) |
| `web/settings_server.py` | its `validate()` / `write_conf()` do the controller writes; now also takes `FEC_ADAPT` |
| `target-solo/.../bin/mav_serial.py` | the Solo's side: `MAV_CMD_USER_3` / `USER_4` |
| `scripts/host/hdmi-menu-preview.py` | PNGs of a few pages over the demo OSD |
| `scripts/host/deploy-menu.cmd` | install on the controller (`deploy-solo.cmd` for the Solo's `mav_serial.py`) |

## Tested so far (2026-12-07, on the PC only)

- `menu.py` under Python 3 with a stand-in settings server: page navigation, OSD writes, Solo read / save / retries
  and refusals, latency step (Solo first, then controller), mode buttons save + bridge restart, parameter read by name,
  whole-table read with gaps filled by index, writes confirmed by the echo, a refused write, 4.7 aliases.
- Every MAVLink message `menu.py` sends parses in pymavlink (v2 parameter messages, v1 `COMMAND_LONG`), and pymavlink's
  v2 `PARAM_VALUE` / `NAMED_VALUE_INT` parse in `menu.py`.
- hdmi_osd builds native and armhf; previews render. Python 2 files pass a Python 2 grammar check.

Still to check on the hardware: everything with real sticks and buttons (stick direction, `MENU_INVERT_Y`), the menu
over live video, Solo settings over the link, and a parameter read / write with the Solo's ArduCopter.
