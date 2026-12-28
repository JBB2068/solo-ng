# Power-on choice: OpenIPC 5 GHz, Stock SoloLink or ask

One Solo-NG controller flies two kinds of vehicle over two kinds of link: the 3DR Solo over stock SoloLink (2.4 GHz,
either Wi-Fi card) and an OpenIPC camera over WFB-NG (5 GHz, needs the dual-band WLE200NX). WFB-NG 2.4 GHz with the
Solo (`VEHICLE=solo_ng`) was removed on 2026-12-13 (Jon); a controller that still has it saved is set to `solo` at
its next boot (`boot.sh`). The settings page (**Vehicle > At power-on**)
or the HDMI menu (**Controller > At power-on**) picks how it starts. The value is `VEHICLE` in `etc/openipc.conf`.

| Choice | `VEHICLE` | At power-on | A + B (3 s) | Fallback to stock |
|---|---|---|---|---|
| OpenIPC 5 GHz | `camera` | Straight into Solo-NG with an OpenIPC air unit (Sphere Link) on `CAMERA_CHANNEL`: video, sticks and telemetry over WFB-NG, plus the camera's IP tunnel | Nothing (back to stock from the settings page) | Never |
| Stock SoloLink (default) | `solo` | Normal 3DR Solo controller: pairing, stock video and app | Only the stock pairing gesture | (already stock) |
| Ask at bootup | `ask` | The controller screen asks (below) | As for the choice made | As for the choice made |

`CAMERA_CHANNEL` (default 161) is the OpenIPC camera's channel. In camera mode every script uses it
(`lib.sh camera_channel`). Camera mode needs a Wi-Fi card that can tune it (the 5.8 GHz WLE200NX). Without one the
controller stays in Solo (stock) mode, so the SoloLink Wi-Fi and the settings page stay reachable.

### Ask at bootup

About 10 s after power-on the controller screen shows a disarmed "vehicle" (the same trick as the idle screen), with
**Stock SoloLink** on A, **OpenIPC 5GHz** on B and the top bar alternating "A=Solo  B=OpenIPC" and a countdown
(with the Solo-NG controller-screen firmware: a full-screen page with the same choices). Jon chose A = Solo,
B = OpenIPC on 2026-12-13.

- **A** click: Stock SoloLink.
- **B** click: OpenIPC 5 GHz (`solo-ng-mode.sh camera --boot`).
- Nothing for `ASK_TIMEOUT_S` (30 s): whatever the controller booted last time (Jon, 2026-12-13), kept in
  `etc/last-boot` (`solo` or `camera`). `boot.sh` writes it for the Stock / OpenIPC power-on choices and
  `boot_ask.py` for an answer; with no file yet it is Stock SoloLink. The countdown names the mode it will start.

`bin/boot_ask.py` does it (log: `boot_ask.log`). It only reads buttons and writes the screen; the chosen script does
the switching.

## Changing it

- **From Solo mode:** the SoloLink Wi-Fi is up. Open `http://10.1.1.1/controller`, pick the vehicle and press **Save (next
  power-on)** or **Save and switch now**.
- **From camera mode:** hold **Preset 1 + Preset 2** for 3 s (settings mode: video pauses, the Wi-Fi comes back), then
  use the page the same way. "Save and switch now" to the Solo is refused while the vehicle is armed.
- With `VEHICLE=camera`, A + B in Solo mode with no Solo paired also starts camera mode (for example after switching to
  Solo mode from the page). With `VEHICLE=solo` or `ask` it doesn't, because A + B is also the stock pairing gesture,
  and never while a Solo is paired.

## On the screen

The controller screen says what is going on (2026-12-08, after "I can't tell what mode it is in"):

| When | Top bar | Shown by |
|---|---|---|
| Power-on, stock modes | "Stock SoloLink" or "Starting OpenIPC 5G" for 6 s | `mode_watch.py` |
| A + B held in stock mode (`VEHICLE=camera`, no Solo paired) | "Switching to WFB-NG" (an OpenIPC page), then on failure the reason, e.g. "No 5GHz card: Stock" | `mode_watch.py`, reason from `solo-ng-mode.sh` (`/var/run/solo-openipc-mode.msg`) |
| Preset 1 in stock mode, no Solo paired | "Menu: WFB-NG only" | `mode_watch.py` |
| Camera mode | "OpenIPC 5G ch161" | `rc_bridge.py` |

Free text only shows on the STM32's flight screens, so with no Solo paired `mode_watch.py` fakes a disarmed vehicle
while a message is up. It has to be steady: 2 Hz, for 8-15 s (power-on mode 15 s from 40 s after power-on, A + B
reasons 10 s, Preset 1 8 s). The first version (1 Hz, 4-6 s, sent while the STM32 was still on its boot picture)
was never seen; Jon's 30 s test at 2 Hz showed the text at the top middle (2026-12-08).

## How it works

- `VEHICLE=ask`: `boot.sh` starts `bin/boot_ask.py` detached (see above).

- `boot.sh` (`VEHICLE=camera`) starts the A + B watcher as usual, then runs
  `solo-ng-mode.sh camera --boot` detached. That waits up to 30 s for `pair_server`, pauses it (so it can't pair a Solo
  and move to runlevel 4), and starts `start-video.sh` and `start-rc.sh --restart-stm32`.
- `/var/run/solo-openipc-camera` marks a camera session. While it exists, `start-rc.sh` starts the IP tunnel.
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
(`camera-settings.md`).

## Install

The power-on choice (four-way on 2026-12-08, three-way since 2026-12-13): PC on the controller's SoloLink, repo root, `scripts\host\deploy-startup.cmd`, then
`sh /opt/solo-openipc/web/restart-web.sh` on the controller. Replaced files are kept as `*.bak-startup`; missing
`CAMERA_CHANNEL` / `ASK_TIMEOUT_S` are appended to the device's `openipc.conf`.

The original two-way choice:

PC on the controller's SoloLink, repo root: `scripts\host\deploy-vehicle.cmd`, then on the controller
`sh /opt/solo-openipc/web/restart-web.sh`. Replaced files are kept as `*.bak-vehicle`, and missing `VEHICLE` / `TUN_*`
keys are appended to the device's `openipc.conf`.
