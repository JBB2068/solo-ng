# First over-the-air test: step by step

Goal: when the WLE200NX arrives, go from "card in the box" to a flown, failsafe-tested link in short, reversible steps.
Each stage has a pass condition; don't move on until it passes. Settings referenced here: `docs/air-unit-settings.md`.

## Stage 0: before the card arrives (desk)

- [ ] Air unit reachable over SSH; originals backed up (`air-unit-settings.md` section 2).
- [ ] Air unit set up: H.264 1280x720@30 4096 kbps, channel 161 / 20 MHz, MCS 1, STBC 0, LDPC 0, link_id 7669206,
      telemetry router **mavfwd**, `drone.key` md5 `c7ac4acb0b60a32030d3fe0513526101`.
- [ ] Controller: `/opt/solo-openipc/keys/gs.key` md5 `31a7a5ec5d9f5afe6122e08a618a94cb` (done 2026-12-03).
- [ ] FC parameters from section 4 written and saved (with the props **off**).

## Stage 1: fit the card (controller off)

1. Power off the controller, swap the miniPCIe card for the WLE200NX, connect both antenna leads.
2. Power on, join `SoloLink_XXXXXX` (the AP still starts: `BOOT_VIDEO=0`), SSH in:
   ```sh
   iw phy phy0 info | grep -E '5805|5745|5825'    # channel 161 = 5805 MHz, must not say "disabled"
   iw list | grep -A 8 'Supported interface modes' | grep monitor
   ```
   Pass: 5805 MHz listed and enabled, monitor mode supported. The phone page status shows "5 GHz card: fitted".
3. If `checknet` rebooted the controller in a loop (wlan0 missing), the card isn't detected: reseat it.

## Stage 2: video on the bench (props off, air unit powered, antennas on, both ends ~2 m apart, low tx power)

1. Start video with the safety revert (the AP comes back after 5 minutes on its own):
   ```sh
   nohup /opt/solo-openipc/start-video.sh --revert 300 >/dev/null 2>&1 &
   ```
   SSH drops (the card leaves AP mode). Watch the HDMI monitor.
2. Pass: live camera picture on HDMI within a few seconds, OSD top-right shows an RSSI (green, around -30 to -50 dBm at
   2 m with low power) and `LOST 0`.
3. After the revert (or hold Preset 1 + Preset 2), reconnect and read the logs:
   `tail /log/solo-openipc/wfb_rx-video.log` (PKT lines: `dec_ok` rising, `lost` ~0), `gst-video.log` (no restarts).
4. If there is no picture: `wfb_rx-video.log` empty PKT counts = wrong channel/width or air unit not transmitting;
   `dec_err` rising = key mismatch (check both md5s) or wrong link_id; packets but no picture = H.265 on the air unit or
   a decoder issue (`gst-video.log`).

## Stage 3: telemetry and sticks on the bench (props off)

1. Start video + the radio side of the RC bridge:
   ```sh
   nohup sh -c '/opt/solo-openipc/start-video.sh && /opt/solo-openipc/start-rc.sh' >/dev/null 2>&1 &
   ```
   (or set `BOOT_VIDEO=1` on the phone page and reboot).
2. Pass, telemetry down: the controller's small screen leaves the "Solo-NG GS" idle screen and shows the vehicle
   (battery, GPS); the HDMI OSD shows flight mode, DISARMED, battery, GPS.
3. Pass, sticks up: in a GCS connected to the FC by USB (Mission Planner, Radio Calibration / RC bars), moving each Solo
   stick moves the matching bar: ch1 roll, ch2 pitch, ch3 throttle, ch4 yaw; a click on Fly / A / B / Pause / RTL moves ch5
   to slot 1 / 2 / 3 / 4 / 6. Directions: the bar follows the stick, **except pitch, which moves the opposite way** (stick
   forward = ch2 below 1500). Compare with Solo mode before you
   reverse anything (pitch: see `RC_REVERSE` in `rc-bridge.md`).
4. Pass, failsafe: with the FC disarmed and the GCS watching messages, hold Preset 1 + Preset 2 (settings mode stops the
   uplink). Within `RC_OVERRIDE_TIME` (1 s) the RC bars stop being overridden, and within `FS_GCS_TIMEOUT` the FC reports a
   GCS failsafe. Leave settings mode again: the link comes back.

## Stage 4: range check on the ground (props off)

1. Air unit at flight power, vehicle on the ground, walk away with the controller.
2. Watch the OSD: RSSI, `FEC` (recovered packets: fine) and `LOST` (unrecoverable: the picture starts to break).
3. Pass: clean video and responsive sticks (RC bars) at a few hundred metres with a ground-level vehicle. Note the RSSI
   where `LOST` starts; that is the margin limit.

## Stage 5: first hover (props on, open field, nobody near)

1. Arm with throttle down + yaw right (`ARMING_RUDDER=2`) in an altitude-holding mode (e.g. Fly button = Loiter).
2. Hover at 2-3 m for a minute; check video latency by eye, stick response, mode changes with the buttons.
3. Failsafe in the air: switch to RTL with the RTL button first and cancel it; then, at a safe height, briefly hold
   Preset 1 + Preset 2 and confirm the vehicle does what `FS_GCS_ENABLE` says (RTL/land), then leave settings mode and
   retake control.
4. Land, disarm (throttle down + yaw left).

## Afterwards

- Record RSSI / FEC / lost numbers, bitrate and MCS in `PROGRESS.md`.
- Step bitrate/MCS up one row at a time (`air-unit-settings.md` section 5).
- Set `BOOT_VIDEO=auto` on the phone page so the controller goes straight to video when the 5 GHz card is fitted.
