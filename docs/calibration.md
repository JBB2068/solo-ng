# ArduPilot calibration (level, IMU, compass)

Started from the HDMI menu (**Calibration** page, both Solo-NG and stock SoloLink mode) or the phone page
(http://10.1.1.1/controller, **Calibration (ArduPilot)** section). Requested by Jon, 2026-12-13.

| Action | MAVLink | What you do |
|---|---|---|
| Level | `MAV_CMD_PREFLIGHT_CALIBRATION` (241), param5 = 2 | vehicle flat and still; done in a second |
| IMU (6 sides) | 241, param5 = 1; the autopilot asks for each side with `MAV_CMD_ACCELCAL_VEHICLE_POS` (42429) | put the vehicle level, on its left side, right side, nose down, nose up, on its back; confirm each (A on "In place: measure", or Pause, or the phone button) |
| Compass | `MAV_CMD_DO_START_MAG_CAL` (42424): all compasses, autosave | pick it up and turn it slowly so each side points down, until every compass shows done |
| Reboot autopilot | `MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN` (246), param1 = 1 | sent by itself 2 s after a level, IMU or compass calibration that worked (Jon, 2026-12-17); the row is there to do it by hand |
| Cancel | compass: `MAV_CMD_DO_CANCEL_MAG_CAL` (42426) | ArduPilot has no IMU-calibration cancel: it ends at the next reboot |

## Safety

- Nothing starts unless a vehicle HEARTBEAT was heard in the last 3 s and it says DISARMED. If it arms during a
  calibration, the controller stops showing it as running. The HDMI menu only opens while disarmed anyway.
- Calibration never touches the stick link (RC override keeps running in Solo-NG mode; stock sends the sticks as
  usual).

- The HDMI menu closes after `MENU_IDLE_S` (2 minutes) without a button, but not while a calibration runs: menu.py then says
  `alive busy` instead of `alive`, and `alive restart` while the autopilot restarts (no telemetry for a while is fine then).
  Closed by hand in the middle, it opens on the Calibration page again.

## How it fits together

- `bin/calib.py`: the state machine (commands with 3 resends until `COMMAND_ACK`, side requests from
  `COMMAND_LONG 42429` or the `STATUSTEXT` "Place vehicle ... and press any key", `MAG_CAL_PROGRESS` /
  `MAG_CAL_REPORT`). Commands go up as MAVLink v1. Firmware that doesn't know 42429 from the GCS gets the old
  `COMMAND_ACK (0, 1)` "key press" instead.
- `bin/menu.py` owns it: it already has the uplink (`MAV_UPLINK_PORT`) and the downlink copy (`MENU_MAV_PORT`) in
  both modes (rc_bridge.py in Solo-NG, stock_menu.py in stock). It also answers `cal <action>` / `cal status` with JSON
  on 127.0.0.1:`CAL_PORT` (14673).
- `web/settings_server.py`: `GET /api/calib` (status) and `POST /api/calib {"action": level|accel|mag|next|cancel|reboot}`,
  forwarded to `CAL_PORT`. The page polls every 1.5 s.

So the phone page needs `MENU=1` (menu.py running) and a vehicle link. In practice that is **stock SoloLink mode**:
in Solo-NG / OpenIPC mode the phone page only exists in settings mode, which pauses the WFB-NG link; use the HDMI
menu there.

## Tested

2026-12-13, on the PC only: `calib.py` + `menu.py` under Python 3 against simulated ArduPilot messages (pymavlink,
v1 and v2): 6 sides to success, compass with 2 compasses to done, level with no answer (3 resends, then failed),
refused while armed, old-firmware `COMMAND_ACK` path, and the `CAL_PORT` JSON.

2026-12-13, real Solo, controller in stock SoloLink mode: Jon ran the calibrations; "worked perfectly".
