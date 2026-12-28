# Last known position (finding a lost drone)

The controller keeps the drone's last GPS position in
`/log/solo-openipc/last-position.json`, so it survives power-off and reinstalls.

## Where it is shown
- **Phone page** (http://10.1.1.1/controller): "Last known position", right under Status:
  latitude/longitude, altitude, when it was recorded, GPS fix and satellites, and an
  **Open in Google Maps** button (`https://maps.google.com/?q=lat,lon`).
  "No position recorded yet" until the first fix.
  In OpenIPC camera mode the page is reached through settings mode (Preset 1 + Preset 2, 3 s).
- **HDMI menu**: main menu > **Last position** (read-only), in both Solo and OpenIPC modes.
- On the controller: `python /opt/solo-openipc/bin/last_pos.py`.

## How it is recorded
`bin/last_pos.py` is fed by the programs that already read the vehicle's MAVLink:
`rc_bridge.py` (OpenIPC / WFB-NG mode) and `stock_menu.py` (stock SoloLink mode, which
`mode_watch.py` now always runs while a Solo is paired). Nothing runs on the Solo.

- Only with a 2D/3D GPS fix.
- Armed: written every 3 s, and once more the moment it disarms (landing or crash spot).
- Disarmed: rewritten every 60 s if the drone moved more than 5 m, so a drone that came
  down and is still powered keeps reporting where it lies.
- Written atomically (temp file + rename + fsync).
- Time: GPS UTC from GPS_RAW_INT (the controller has no clock of its own); the controller
  clock only if it is already set.

Messages: HEARTBEAT, GLOBAL_POSITION_INT, GPS_RAW_INT (lat/lon fallback).
