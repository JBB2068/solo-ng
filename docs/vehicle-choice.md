# Power-on choice: OpenIPC 5 GHz, WFB-NG 2.4 GHz, Stock SoloLink or ask

One Solo-NG controller flies two kinds of vehicle over two kinds of link. The settings page (**Vehicle > At power-on**)
or the HDMI menu (**Controller > At power-on**) picks how it starts. The value is `VEHICLE` in `etc/openipc.conf`. It
needs the switch install (`BOOT_MODE=stock`, see `solo-ng-switch.md`).

| Choice | `VEHICLE` | At power-on | A + B (3 s) | Fallback to stock |
|---|---|---|---|---|
| OpenIPC 5 GHz | `camera` | Straight into Solo-NG with an OpenIPC air unit (Sphere Link) on `CAMERA_CHANNEL`: video, sticks and telemetry over WFB-NG, plus the camera's IP tunnel | No switch (the top bar shows "Camera mode") | Never |
| WFB-NG 2.4 GHz | `solo_ng` | Pairs with the Solo as a stock controller, then switches the controller and the Solo to Solo-NG on `CHANNEL` by itself (what A + B does). Tries for `NG_BOOT_WAIT_S` (180 s); if the Solo never agrees it stays stock | Back to stock and again | Yes, after 45 s of silence while disarmed |
| Stock SoloLink (default) | `solo` | Normal 3DR Solo controller: pairing, stock video and app | Switches the controller **and** the Solo to Solo-NG and back | Yes, after 45 s of silence while disarmed |
| Ask at bootup | `ask` | The controller screen asks (below) | As for the choice made | As for the choice made |

Two channels: `CHANNEL` is the Solo's WFB-NG channel (2.4 GHz with the stock card, kept in step with the Solo by the
page), `CAMERA_CHANNEL` (default 161) the OpenIPC camera's. In camera mode every script uses `CAMERA_CHANNEL`
(`lib.sh camera_channel`). Camera mode needs a Wi-Fi card that can tune it (the 5.8 GHz WLE200NX). Without one the
controller stays in Solo (stock) mode, so the SoloLink Wi-Fi and the settings page stay reachable. Likewise
`solo_ng` needs a card that can tune `CHANNEL`.

### Ask at bootup

About 10 s after power-on the controller screen shows a disarmed "vehicle" (the same trick as the idle screen), with
**OpenIPC 5GHz** on A, **WFB-NG 2.4GHz** on B, and the top bar alternating "Pause=Stock SoloLink" and a countdown.

- **A** click: OpenIPC 5 GHz (`solo-ng-mode.sh camera --boot`).
- **B** click: WFB-NG 2.4 GHz (`solo-ng-mode.sh ng-boot`: pair, then switch).
- **Pause** click, or nothing for `ASK_TIMEOUT_S` (30 s): Stock SoloLink.

`bin/boot_ask.py` does it (log: `boot_ask.log`). It only reads buttons and writes the screen; the chosen script does
the switching.

## Changing it

- **From Solo mode:** the SoloLink Wi-Fi is up. Open `http://10.1.1.1/`, pick the vehicle and press **Save (next
  power-on)** or **Save and switch now**.
- **From camera mode:** hold **Preset 1 + Preset 2** for 3 s (settings mode: video pauses, the Wi-Fi comes back), then
  use the page the same way. "Save and switch now" to the Solo is refused while the vehicle is armed.
- With `VEHICLE=camera`, A + B in Solo mode with no Solo paired also starts camera mode (for example after switching to
  Solo mode from the page). With `VEHICLE=solo` it doesn't, because A + B is also the stock pairing gesture.

## On the screen

The controller screen says what is going on (2026-12-08, after "I can't tell what mode it is in"):

| When | Top bar | Shown by |
|---|---|---|
| Power-on, stock modes | "Stock SoloLink", "WFB-NG: pairing Solo" or "Starting OpenIPC 5G" for 6 s | `mode_watch.py` |
| A + B held in stock mode | "Switching to WFB-NG", then on failure the reason: "No Solo paired", "Solo not answering", "Solo: refused ...", "Card can't use chN", "No 5GHz card: Stock" | `mode_watch.py`, reason from `solo-ng-mode.sh` (`/var/run/solo-openipc-mode.msg`) |
| WFB-NG 2.4 GHz at power-on gave up | "No WFB-NG: Stock" | the same |
| Preset 1 in stock mode, no Solo paired | "Menu: WFB-NG only" | `mode_watch.py` |
| WFB-NG mode | "WFB-NG ch1" (the mode and channel; replaces "Solo-NG GS" unless `IDLE_TEXT` was changed) | `rc_bridge.py` |
| Camera mode | "OpenIPC 5G ch161" | `rc_bridge.py` |

Free text only shows on the STM32's flight screens, so with no Solo paired `mode_watch.py` fakes a disarmed vehicle
while a message is up. It has to be steady: 2 Hz, for 8-15 s (power-on mode 15 s from 40 s after power-on, A + B
reasons 10 s, Preset 1 8 s). The first version (1 Hz, 4-6 s, sent while the STM32 was still on its boot picture)
was never seen; Jon's 30 s test at 2 Hz showed the text at the top middle (2026-12-08).

**HDMI band (optional, `STOCK_HDMI_BANNER=1`, off by default):** `mode_watch.py` draws two lines at the bottom of the HDMI splash
(`bin/hdmi_banner.py`, the OSD font): "Mode: Stock SoloLink - no Solo paired", then the last message (amber, 2 min)
or "At power-on: <choice> (change: 10.1.1.1)". During Ask at bootup it shows the A / B / Pause choices; while
`ng-boot` waits it says so. It stops drawing (and clears the band) once a Solo pairs, and while a Solo-NG session
owns the HDMI output.

## How it works

- `VEHICLE=solo_ng`: `boot.sh` starts `solo-ng-mode.sh ng-boot` detached. It waits for `/var/run/solo.ip` to name the
  Solo (stock pairing), then runs `solo-ng-mode.sh ng` (asks the Solo's `air_ctl.py`, which refuses if armed, hot or
  mismatched) every few seconds until it works or `NG_BOOT_WAIT_S` has passed.
- `VEHICLE=ask`: `boot.sh` starts `bin/boot_ask.py` detached (see above).

- `boot.sh` (`BOOT_MODE=stock`, `VEHICLE=camera`) starts the A + B watcher as usual, then runs
  `solo-ng-mode.sh camera --boot` detached. That waits up to 30 s for `pair_server`, pauses it (so it can't pair a Solo
  and move to runlevel 4), and starts `start-video.sh` and `start-rc.sh --restart-stm32`, as the Solo switch does,
  without asking a Solo.
- `/var/run/solo-openipc-camera` marks a camera session. While it exists, `rc_bridge.py` skips the A + B switch, the
  45 s fallback and adaptive FEC (all three talk to the Solo), and `start-rc.sh` starts the IP tunnel.
- `solo-ng-mode.sh stock` (page) ends it like a Solo-NG session: RC bridge and video off, SoloLink AP back, pairing
  resumed.

## IP tunnel to the camera

OpenIPC's WFB-NG firmware always runs `wfb_tun` (camera `10.5.0.10`). In camera mode the controller runs the other end:

| | Controller | Camera (`/usr/bin/wifibroadcast`) |
|---|---|---|
| Address | `TUN_ADDR=10.5.0.1/24` | `10.5.0.10/24` |
| Radio port GS → camera | `wfb_tx -p 160` (`TUN_TX_RADIO_PORT`) | `wfb_rx -p 160` |
| Radio port camera → GS | `wfb_rx -p 32` (`TUN_RX_RADIO_PORT`) | `wfb_tx -p 32` |
| Local UDP | `wfb_rx` → 5800 → `wfb_tun` → 5801 → `wfb_tx` | the same |

The stock kernel has no TUN driver: `start-rc.sh` loads `lib/tun.ko` (built by `build/build-tun.sh`) and makes
`/dev/net/tun` if needed. The tunnel is best effort: if it can't start, video and sticks still run. `TUNNEL=0` turns
it off. Logs: `wfb_tun.log`, `wfb_tx-tun.log`, `wfb_rx-tun.log`.

The HDMI menu's **Camera (air side)** page uses the tunnel to read and change the camera's settings
(`camera-settings.md`). Not done yet: the latency ↔ range slider and the phone page's Solo section still talk to the
Solo only.

## Install

The four-way choice (2026-12-08): PC on the controller's SoloLink, repo root, `scripts\host\deploy-startup.cmd`, then
`sh /opt/solo-openipc/web/restart-web.sh` on the controller. Replaced files are kept as `*.bak-startup`; missing
`CAMERA_CHANNEL` / `NG_BOOT_WAIT_S` / `ASK_TIMEOUT_S` are appended to the device's `openipc.conf`.

The original two-way choice:

PC on the controller's SoloLink, repo root: `scripts\host\deploy-vehicle.cmd`, then on the controller
`sh /opt/solo-openipc/web/restart-web.sh`. Replaced files are kept as `*.bak-vehicle`, and missing `VEHICLE` / `TUN_*`
keys are appended to the device's `openipc.conf`.
