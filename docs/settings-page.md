# Phase 6: phone settings page

A small web page served by the controller: `http://10.1.1.1/controller` (port 8080; `http://10.1.1.1/` itself opens Solo Web Utility,
`web-front.md`), opened from a phone joined to the controller's
SoloLink Wi-Fi (`SoloLink_XXXXXX`, WPA2).

Most of these settings, plus the camera's settings and ArduPilot parameters, can also be changed in Solo-NG mode
without pausing video, from the HDMI settings menu (Preset 1 click, `hdmi-menu.md`).

## Sharing the single Wi-Fi card: settings mode

The controller has one Wi-Fi card. While it receives video it is in 5.8 GHz monitor mode, so the SoloLink AP (and with it
the phone page and SSH) is down. **Settings mode** swaps the card back:

| | Normal | Settings mode |
|---|---|---|
| Enter / leave | | **Hold Preset 1 + Preset 2 for 3 s** (either way), or the page's "Back to video" button |
| Wi-Fi card | 5.8 GHz monitor: video + MAVLink link | SoloLink AP: phone page, SSH |
| Video, RC uplink, telemetry | running | paused (the radio `wfb_tx`/`wfb_rx` are stopped) |
| Sticks bridge, controller screen | running | running; top bar shows `Settings 10.1.1.1` |

Outside camera mode there is no video to pause: the AP is always up and the page is
always reachable. Leaving settings mode then just clears the top-bar text. Settings mode is not kept over a reboot.

**Settings mode is refused while the vehicle is armed**, because it would stop the RC override uplink. The bridge keeps
the last armed/disarmed state from the vehicle's HEARTBEAT, so a link loss in flight still counts as armed. While armed:

- the Preset 1 + Preset 2 hold does nothing except show `ARMED: no settings` in the top bar for 5 s;
- the page's settings-mode button and "Save and apply" (which restarts the bridge) get HTTP 409 with an error;
- `settings-mode.sh on` and `apply` exit with code 2 and log "vehicle armed: refusing".

Leaving settings mode is always allowed. Disarming clears the lock at the next heartbeat. If the vehicle was lost or
powered off while armed, power-cycling the controller clears it. The state is `veh_armed` in
`/var/run/solo-openipc-rc.status`.

Alternatives considered: a USB Wi-Fi dongle as a second card (no pause, but extra hardware and power on the controller's
USB), or the AP for only the first minutes after boot (no way back without a reboot).

## What the page can change

All values are checked against a whitelist on the controller before anything is written. Only
`/opt/solo-openipc/etc/openipc.conf` (backup `openipc.conf.bak-web` on every save) and the key files are written.

| Section | Settings (`openipc.conf`) | Takes effect |
|---|---|---|
| Vehicle | `VEHICLE` (OpenIPC 5 GHz, Stock SoloLink, Ask at bootup; `vehicle-choice.md`), `CAMERA_CHANNEL` | at the next power-on, or "Save and switch now" |
| Radio link | `BANDWIDTH`, `LINK_ID`, uplink `MAV_MCS`, `MAV_FEC_K/N`, telemetry copies `MAV_GCS_FWD` (up to 4 `ip:port`) | on "Back to video" (video and radio restart) |
| Sticks | `RC_MAP` (source per channel), `RC_REVERSE`, `RC_TRIM`, `RC_SCALE`, `RC_RATE_HZ`, `MODE_BUTTONS` (an ArduCopter mode or FLTMODE slot for press / short hold / long hold of Fly, Home, Pause, A, B) | on Save (the bridge restarts within ~1 s) |
| Screen and power | `IDLE_SCREEN`, `IDLE_TEXT`, `IDLE_SLEEP_MIN`, `DVR_AUTO_ARM`, `CAM_MAX_POWER_ARMED` (OpenIPC camera at full transmit power from arming until it restarts), A/B labels `BUTTON_LABEL_A/B` (flight screen, 19 chars), HDMI menu button `MENU_BUTTON` (Preset 1, Preset 2 or Camera long hold), `SETTINGS_PIN` | on Save (bridge settings when the sticks restart) |
| Keys | download `gs.key` / `drone.key`, upload `gs.key` (64 bytes; the controller's now-stale `drone.key` is removed), generate a new pair (`wfb_keygen`) | at the next video start |
| Downloads (second section, under Status) | camera recordings (`DVR_DIR`, `.ts`) and controller `.tlog` files (`TLOG_DIR`), with Download / Delete; the paired Solo's own logs in Stock SoloLink mode (`/log/dataflash/*`, saved as `solo-<name>.bin`, and `/log/*.tlog*`), read over the controller's SSH login to the Solo and streamed through, never deleted | nothing to apply |
| Air unit | read-only snippet of the matching `wfb.yaml` / `wfb.conf` / majestic lines | copy to the air unit |

Video bitrate, resolution, codec and downlink MCS live on the air unit, so the page only shows what to set there.
Replaced keys are kept in `/opt/solo-openipc/keys/old-<date>-<time>/`.

Status (every 2 s): mode, 5 GHz card present, live stick values, bridge and idle-screen state, last video-link packet /
FEC / RSSI numbers from `wfb_rx`, telemetry packets, temperature, uptime, key fingerprints.

## Security

- Trust boundary: the SoloLink WPA2 password. Optional `SETTINGS_PIN` (up to 8 digits) adds a PIN the page asks for once
  per browser session (`X-PIN` header).
- Answers only on the AP address (`SETTINGS_IP`, default 10.1.1.1) and 127.0.0.1.
- Never edits `/etc` and never restarts stock services; it only runs `settings-mode.sh` and `wfb_keygen`.

## Files

| File | Role |
|---|---|
| `web/settings_server.py` | Python 2.7 `BaseHTTPServer` (threaded), JSON API + the page |
| `web/index.html` | the page (plain HTML/JS, no external files, works offline) |
| `web/restart-web.sh` | restart the server after a deploy |
| `settings-mode.sh` | `on` / `off` / `toggle` / `apply` / `status` |
| `lib.sh` | shared `card_can_tune` check |
| `start-rc.sh --radio-only`, `stop-rc.sh --radio-only` | restart only the MAVLink radio pair |
| `bin/rc_bridge.py` | Preset 1 + Preset 2 hold detection, top-bar text from `/var/run/solo-openipc-shot.txt` |
| `boot.sh` | starts the server (restart loop, log `/log/solo-openipc/web.log`) |

Deploy: `scripts\host\deploy-web.cmd`, then reboot or `sh /opt/solo-openipc/web/restart-web.sh`.

API: `GET /api/status`, `GET|POST /api/settings`, `POST /api/apply`, `POST /api/mode {"mode":"settings"|"video"}`,
`GET /api/keys/gs.key|drone.key`, `POST /api/keys/gs.key` (raw 64 bytes), `POST /api/keys/generate`,
`GET /api/dvr|tlog` and `/api/dvr|tlog/file/<name>`, `POST /api/dvr|tlog/delete {"name"}`,
`GET /api/solo/logs` and `/api/solo/file/<name>` (Solo logs, streamed). With a page PIN, plain download links send it in
the `solong_pin` session cookie instead of `X-PIN`.

## Tested (2026-12-03, stock 2.4 GHz card, from the PC on the SoloLink Wi-Fi)

- Server starts at boot; page and API answer on 10.1.1.1 port 80 (and 8080, for old bookmarks).
- Saving the unchanged settings leaves `openipc.conf` byte-identical (md5 and diff); a trim/text change writes only those two
  lines and keeps their comments; changing back restores them.
- Rejected with HTTP 400: channel 14, `IDLE_TEXT` with `$(...)`, an unknown key, FEC k > n, a 5-byte key file.
- `/api/apply` restarts the bridge; `/api/mode` on/off writes and clears the flag and the top-bar text; with no 5 GHz card
  "off" stays on the AP as designed.
- Key generate (instant), drone.key download (64 bytes), gs.key upload. The real `config/keys/gs.key`
  (md5 `31a7a5ec...`) is now installed as `/opt/solo-openipc/keys/gs.key`; the test-generated pair was removed.

- Preset 1 + Preset 2 hold: works on the real buttons (Jon, 2026-12-03). The first version waited for both bits in the
  event's u16 "mask", which turned out not to be a button bitmap on Open Solo 4 (values like 0x31, 0x80), so it never
  fired. Seen events per button: 0 press, 2 click release, 5 held ~3 s, 7/8 release after a hold. The bridge now
  toggles when both Presets send event 5 within 1.5 s.

- Armed guard (`scripts/target/test-armed-guard.sh`, fake vehicle on the downlink port, 2026-12-03): armed, and armed then
  silent (link loss), both give `settings-mode.sh on` exit 2 and HTTP 409 for `/api/mode` settings and `/api/apply`;
  disarmed, all three are accepted again. The first version used `grep -x`, which never matches on BusyBox 1.21.1, so the
  shell check failed open; it now uses `grep '^...$'`. The Preset-hold refusal itself still needs a real armed vehicle.

Still to check: the page on a phone, and video pause/resume once the 5 GHz card is fitted.
