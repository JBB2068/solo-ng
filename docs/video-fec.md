# Video link for the OpenIPC camera: adaptive FEC, adaptive link (alink) or fixed

Camera mode only (VEHICLE=camera, 5 GHz WLE200NX, IP tunnel on). Restored 2026-12-14 from the
2026-12-04 Solo version (commit a345cf9), which was deleted with WFB-NG-with-the-Solo.

## What it does

WFB-NG sends video in blocks of k data packets plus n-k repair packets (k/n). The controller's
`wfb_rx` can rebuild a block as long as any k of its n packets arrive. More repair packets keep
the picture clean further out, at the cost of airtime.

- `VIDEO_FEC=auto` (default): `bin/fec_ctl.py` reads the controller's `wfb_rx-video.log` once a
  second (packets rebuilt by FEC and packets lost) and steps the camera through `FEC_LEVELS`
  (default `8/9 8/10 8/12 8/14`), starting at `FEC_START` (8/12, OpenIPC's default):
  - up one level when more than 40 % of the current repair capacity is in use,
  - up to at least the start level on any lost packet,
  - down one level after 10 clean seconds (under 20 % of the lower level's capacity),
    never within 20 s of a step up,
  - back to the start level after 3 s without video.
- `VIDEO_FEC=alink`: OpenIPC adaptive link (Jon chose it 2026-12-14, "something like alink").
  The camera's own `alink_drone` (part of OpenIPC's wfbng firmware; `flash-camera.ps1` had
  removed it from rc.local) picks a profile (video bitrate, MCS, FEC) from a link score the
  controller sends it. See "alink" below. Adaptive FEC is off in this mode.
- `VIDEO_FEC=8/9`, `8/10`, `8/12`, `8/14` or `8/16`: fixed FEC. That is the "off" switch for both.

Adaptive FEC does not change the video bitrate; alink does.

## alink

The ground half of OpenIPC's adaptive-link (`alink_gs`, Python 3 + wfb-server JSON stats) does
not fit the controller, so `fec_ctl.py` has a Python 2.7 port that reads the same numbers from
`wfb_rx-video.log`: best antenna RSSI and SNR (score 1000-2000, alink_gs 2025 defaults: weights
0.5 / 0.5, SNR 12-38 dB, RSSI -80 to -30 dBm; RSSI only if the card reports no SNR), FEC
rebuilt and lost counts, and a keyframe request code when packets were lost or video just
started. It sends the score to the camera (UDP 10.5.0.10:9999, over the tunnel) 5 times a
second, repeating the last one for up to 1.6 s after the newest stats line (wfb_rx logs once a
second; alink_drone drops to its lowest profile after 1 s without a score).

When the session starts in alink mode the camera side:
- backs up `/etc/alink.conf` and `/etc/txprofiles.conf` once (`*.bak-solo-ng`),
- sets `allow_set_power=0` (the camera page's TX power stays in charge),
  `get_card_info_from_yaml=1` (keeps `ldpc 0` / `stbc 0` from wfb.yaml, needed by the
  controller's AR9280) and `osd_level=0`,
- writes the controller's profiles (`ALINK_PROFILES` in `fec_ctl.py`: 1 to 8 Mbps, MCS 0-3,
  FEC 8/12 down to 2/3 at the weak end, long GI, keyframe every second), only if the camera's
  file has the same 11-column layout,
- starts `alink_drone` if it isn't running (not added to rc.local: the controller starts it
  each time).

Leaving alink mode (any other VIDEO_FEC) stops `alink_drone` and puts the camera's radio rate,
FEC and bitrate (majestic reload) back to its saved settings, without restarting its radio.
After a camera mode session ends with alink on, alink_drone stays at its lowest profile until
the next session or a camera reboot.

## How it reaches the camera

Nothing is installed on the camera. `fec_ctl.py` keeps one SSH session open over the tunnel
(10.5.0.10, same dbclient and key as `bin/camera.py`) running a small shell loop. The controller
sends the wanted `k n` every 2 s; the camera applies it with OpenIPC's wfb_tx control port
(`wfb_tx ... -C 8000`, `wfb_tx_cmd 8000 set_fec -k K -n N`) when it differs, so it is re-applied
if the camera restarts wifibroadcast. If nothing arrives for 10 s (link lost, controller off or
back in stock mode), the camera goes back to its own `wfb.yaml` fec_k / fec_n.

It never touches the stick uplink (the controller's own `wfb_tx`, MAV_FEC_K/N). It runs as a
separate process at nice 5, started by `start-rc.sh` in camera mode and stopped by `stop-rc.sh`;
the RC bridge does not depend on it.

## Where to see / change it

- Phone page (http://10.1.1.1/controller), Radio link: "Video link (camera)". Status shows the mode and
  the ratio the camera reports (only while camera video runs; in settings mode it is paused).
- HDMI menu, Ground station: "Video link" (Adaptive FEC / Adaptive link / Fixed ...) and
  "Video FEC / MCS now" (plus the alink score).
- HDMI OSD: the camera's current k/n (and MCS with alink, e.g. "8/12 M2") in blue next to the
  signal strength.
- Log: `/log/solo-openipc/fec_ctl.log` (every level change and its reason).
- Status file: `/var/run/solo-openipc-fec`.

Changes apply within a second (openipc.conf is re-read), no restart.

## Not yet tested on hardware

Needs the camera's firmware to start wfb_tx with `-C 8000` and ship `wfb_tx_cmd` (current
OpenIPC wifibroadcast-ng does), and `alink_drone` for alink. If not, the status shows the
camera's error. Whether the AR9280 reports SNR in wfb_rx's RX_ANT lines is also unchecked (the
score then uses RSSI only). Bench-tested here with fake camera tools only.
