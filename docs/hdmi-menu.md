# HDMI settings menu

A settings menu drawn over the HDMI video in Solo-NG mode, worked with the right stick and the A / B buttons. It
changes the controller's settings, the OpenIPC camera's settings (over the IP tunnel) and the vehicle's ArduPilot
parameters, without the phone page or settings mode. Solo-NG runs with an OpenIPC camera only (`VEHICLE=camera`):
WFB-NG with the 3DR Solo, and with it the menu's Solo page and latency step, was deleted on 2026-12-13.

![ArduPilot parameters page](images/hdmi-menu-params.png)

More previews: `python3 scripts/host/hdmi-menu-preview.py OUTDIR` in WSL (main, OSD look, parameters and camera pages
over the demo OSD).

## In Solo (stock) mode

Since 2026-12-13 (Jon) the OSD and this menu also run in stock SoloLink mode. `bin/mode_watch.py` starts
`bin/stock_menu.py` there, which runs `hdmi_osd` with its stock tlog copy and `menu.py --stock`, and plays the
bridge's part passively: Preset 1 long hold opens it while a Solo is paired and disarmed, the right stick is copied
from the stm32 daemon's RC packets, buttons come from TCP 5016, and parameter traffic goes up through one of
telem_ctrl's own sockets. Pages: OSD look, Controller (power-on mode, switch to Solo-NG), ArduPilot parameters,
Calibration, Last position, Status. Differences from Solo-NG: the sticks are not held at 1500 (stock sends them straight to the Solo; the menu is
disarmed-only), and A / B / Pause also reach the stock software. Logs: `/log/solo-openipc/stock_menu.log`,
`osd-stock.log`, `menu-stock.log`. `OSD=0` / `MENU=0` in `openipc.conf` turn either off.

Solo Web Utility on the Solo (1.3 and later) has its own, smaller menu on the same button. From the version with `controller_has_menu` (osd_menu.py) it asks
the controller first (UDP 14674, "menu?" -> "menu own") and leaves the button to this menu. An older one draws its own: when its page arrives (UDP 14591 from the Solo), this menu closes and
leaves Preset 1 to the Utility until the Solo disconnects, so two menus never follow the stick together for more than a moment. Worked on `SoloLink_XXXXXX` on 2026-12-16.

Controller buttons page (Jon, 2026-12-16): A / B click, short hold and long hold, and which button opens this menu (takes effect at once).
Fly, Pause and Home are fixed by the Solo. Tests: `scripts/host/test-stock-menu.py`.

A / B in stock mode (Controller buttons page here, and "Solo A / B buttons" on the phone page): the Solo itself acts
on them. Click = shotmanager's setting (app port TCP 5507, as the Solo app sets it); short hold (2 s, on
release) and long hold (3 s) = Open Solo's `[extFunctions]` in the Solo's `/usr/bin/extSettings.conf`,
read and rewritten over SSH with the stock Solo root login (Jon's choice, 2026-12-14; nothing installed on
the Solo, first backup `extSettings.conf.bak-solong`). Code: `bin/solo_holds.py` (`python solo_holds.py`
prints them).

Camera button in stock mode (`stock_menu.py`, `CAM_BUTTON=1`): a GoPro in the 3DR gimbal is left to
shotmanager (the OSD shows its GOPRO_HEARTBEAT state); any other camera (SIYI through ArduPilot) gets
MAV_CMD_VIDEO_START / STOP_CAPTURE through telem_ctrl and REC shows on the OSD from the COMMAND_ACK.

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
changes. The status line under the rows says what happened ("Saved 2 parameters on the vehicle", "Vehicle not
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
| Ground station | link channel (5 GHz), uplink MCS, uplink FEC k / n, video link (VIDEO_FEC: Adaptive FEC, Adaptive link (alink) or a fixed FEC k/n, applies at once, docs/video-fec.md), stick rate (RC_RATE_HZ, 20-100 Hz, default 100); bandwidth, link ID and video signal read-only. A new channel is set on the camera first (over the tunnel, `wireless.channel`), then in `openipc.conf` (CAMERA_CHANNEL) and the controller's radio restarts on it (`settings-mode.sh relink`). If the camera doesn't answer, nothing changes and a second Save changes the controller only. MCS / FEC restart the uplink radio (`settings-mode.sh radio`), stick rate restarts the bridge. All refused while armed (Jon, 2026-12-14) | Save |
| Camera (air side) | the OpenIPC camera's resolution, frame rate, bitrate, keyframes, mirror / flip, TX power and MCS, read and written over the IP tunnel (`camera-settings.md`) | Save to camera |
| OSD look | units, distance / speed unit, text size, panel colour, opacity, messages bar, Wi-Fi link panel (Solo mode: signal, speed, retries, lost packets to the Solo) | at once (hdmi_osd re-reads `openipc.conf` within 1 s) |
| Flight mode buttons | A, B, Pause, Home x click / short hold / long hold: an ArduCopter mode (not Land) or a mode slot. Fly is fixed: click Loiter, hold arm / take off / land (Jon, 2026-12-08) | Save restarts the bridge |
| Controller | vehicle at power-on, screen sleep, record when armed, menu button (Preset 1, Preset 2 or Camera long hold); Use Browser Setup (video pauses, the SoloLink Wi-Fi comes back for http://10.1.1.1/controller) | vehicle: next power-on |
| ArduPilot parameters | common parameters with friendly units and steps (RTL altitude and speed, loiter speed, climb / descent rate, lean angle, fence, link-loss action, `RC_OVERRIDE_TIME`, battery failsafe), and **All parameters**: the whole table by prefix (`ATC`, `BATT`, ...) | Save to vehicle |
| Calibration | ArduPilot level, IMU (6 sides) and compass calibration, reboot autopilot (`calibration.md`) | on the vehicle |
| Last position | last known GPS position of the drone, read-only (docs/last-position.md) | |
| Status | video signal, FEC / lost, controller CPU temperature, channel, sticks | |

Channel, link ID and keys are not editable here: both ends must change together and a mistake drops the link, so they
stay on the phone page (Solo mode or settings mode).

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
- Target: system `TARGET_SYSID`, component `TARGET_COMPID` (1, the autopilot). Values aren't written while the vehicle
  is armed because the menu can't be open then.

## How it fits together

```
STM32 sticks/buttons -> stm32 daemon -> rc_bridge.py --"stick r p t y", "btn id ev", "open", "close why"--> menu.py
                                            ^   (UDP 127.0.0.1:MENU_PORT 14670)                               |
                                            +--------- "alive", "close" (MENU_CTL_PORT 14671) ------------------+
wfb_rx telemetry -> rc_bridge.py -- copy of the downlink MAVLink (MENU_MAV_PORT 14672) ---------------------> menu.py
menu.py -- "MENU" text (OSD_EXTRAS_PORT 14591) --> hdmi_osd: centred panel over the OSD
menu.py -- MAVLink (MAV_UPLINK_PORT 14560 -> wfb_tx) --> ArduPilot (parameters)
menu.py -> web/settings_server.py validate() + write_conf() -> etc/openipc.conf (same whitelist as the phone page)
```

- **Drawing (`build/hdmi_osd`):** `menu.py` sends the whole visible page as one text datagram on every change and once a
  second (`MENU`, `T` title, `R` rows with flags, `S` status, `H` hint; see `menu_feed` in `hdmi_osd.c`). hdmi_osd draws
  it last, in the middle of the screen, scaled with `OSD_TEXT_SIZE`, hides the reticle and the message bar under it,
  and raises the plane opacity to 92 % while it shows (the video stays visible at the edges). It hides the menu by
  itself 3 s after the last message, so a stopped `menu.py` can't leave it on screen. Needs `OSD=1` and
  `OSD_STYLE=panels` (the default); the classic Python OSD has no menu.

## Settings (`etc/openipc.conf`)

| Key | Default | |
|---|---|---|
| `MENU` | 1 | 0 = no menu (bridge ignores the button, `menu.py` not started) |
| `MENU_BUTTON` | preset1 | `preset1`, `preset2` or `camera`: a long hold (~3 s) opens / closes |
| `MENU_IDLE_S` | 120 | closes after this long without input |
| `MENU_INVERT_Y` | 0 | 1 if stick forward moves the selection down |
| `MENU_PORT`, `MENU_CTL_PORT`, `MENU_MAV_PORT` | 14670, 14671, 14672 | local UDP ports |
| `CAL_PORT` | 14673 | local UDP: the phone page asks `menu.py` to calibrate (`calibration.md`) |

## Files

| File | Role |
|---|---|
| `bin/menu.py` | the menu: pages, values, saving, camera and ArduPilot messages (Python 2.7; also runs under 3 for previews) |
| `bin/calib.py` | ArduPilot calibration state machine, used by `menu.py` (`calibration.md`) |
| `bin/rc_bridge.py` | open / close, safety, roll / pitch hold, forwards sticks, buttons and the downlink |
| `build/hdmi_osd/hdmi_osd.c` | draws the `MENU` text (`--menu-file` for previews) |
| `start-rc.sh`, `stop-rc.sh` | start / stop `menu.py` with the bridge (restart loop, log `menu.log`) |
| `web/settings_server.py` | its `validate()` / `write_conf()` do the controller writes |
| `scripts/host/hdmi-menu-preview.py` | PNGs of a few pages over the demo OSD |
| `scripts/host/deploy-menu.cmd` | install on the controller |

## Tested so far (2026-12-07, on the PC only)

- `menu.py` under Python 3 with a stand-in settings server: page navigation, OSD writes, mode buttons save + bridge restart, parameter read by name,
  whole-table read with gaps filled by index, writes confirmed by the echo, a refused write, 4.7 aliases.
- Every MAVLink message `menu.py` sends parses in pymavlink (v2 parameter messages, v1 `COMMAND_LONG`), and pymavlink's
  v2 `PARAM_VALUE` / `NAMED_VALUE_INT` parse in `menu.py`.
- hdmi_osd builds native and armhf; previews render. Python 2 files pass a Python 2 grammar check.

Still to check on the hardware: everything with real sticks and buttons (stick direction, `MENU_INVERT_Y`), the menu
over live video, and a parameter read / write with the camera vehicle's ArduPilot.
