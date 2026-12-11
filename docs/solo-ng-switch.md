# Switching between Solo and Solo-NG (hold A + B)

One Solo-NG controller flies the 3DR Solo both ways:

- **Solo (stock):** the normal SoloLink Wi-Fi link: pairing, stock video on HDMI, stock telemetry, the phone app.
- **Solo-NG:** WFB-NG on both sides. Video and telemetry come down over WFB-NG, and the sticks go up as MAVLink
  `RC_CHANNELS_OVERRIDE` (see `solo-air.md`, `rc-bridge.md`, `osd.md`).

For a copter with an OpenIPC camera and no Solo, set **Vehicle = OpenIPC camera** on the settings page instead
(`VEHICLE=camera`, `vehicle-choice.md`): the controller then starts straight in Solo-NG and A + B doesn't switch.

The controller boots into stock mode (`BOOT_MODE=stock`). **Hold A + B for 3 s** to switch both the controller and the Solo
to Solo-NG. Hold A + B again to switch both back. A switch is refused while the vehicle is armed, so nothing can pause the
stick link in flight.

## How a switch works

**Stock → Solo-NG** (controller `bin/mode_watch.py` → `solo-ng-mode.sh ng`):

1. `mode_watch.py` listens to the stock button events (TCP 5016, a second client next to the stock app). A and B both
   reporting "held" within 1.5 s runs `solo-ng-mode.sh ng`.
2. That needs a paired Solo (`/var/run/solo.ip`, not `127.0.0.1`) and a card that can tune `CHANNEL`. It sends
   `SOLO-NG ng` over the SoloLink Wi-Fi to UDP `SOLO_CTL_PORT` (5710) on the Solo.
3. The Solo's `bin/air_ctl.py` answers only the controller (10.1.1.1). It replies `ok`, `refused armed` (it checks with
   `start-air.sh --check`, which reads the flight controller's heartbeat) or `refused hot NN`, then runs `start-air.sh`.
4. On `ok` the controller pauses `pair_server` (SIGSTOP), runs `init 3` (this stops the stock runlevel-4 daemons), and
   runs `start-video.sh` and `start-rc.sh --restart-stm32`. If that fails, it goes back to stock.

**Solo-NG → stock** (controller `bin/rc_bridge.py`, A + B held):

1. `rc_bridge.py` sends `COMMAND_LONG` 31010 (`MAV_CMD_USER_1`, param1 = 1) over the WFB-NG uplink every 0.3 s, for up
   to 8 s.
2. The Solo's `mav_serial.py` answers it itself (the Pixhawk never sees it). It sends `COMMAND_ACK` 0 and writes
   `/var/run/solo-openipc-air.gostock`, or sends 1 if armed. Two seconds later `air_ctl.py` runs `stop-air.sh`. It reruns
   `stop-air.sh` every 5 s until that writes `/var/run/solo-openipc-air.stopped`.
3. On the ACK the controller runs `solo-ng-mode.sh stock`. That runs `stop-rc.sh --restart-stm32` and `stop-video.sh`,
   then resumes and kills `pair_server`. init respawns it, it re-pairs with the Solo and moves to runlevel 4 (stock).
   If the Solo doesn't answer within 8 s, the controller goes to stock on its own only if no vehicle has been heard for
   more than 3 s and the last state was disarmed. Otherwise the top bar shows "Solo not answering".

**Fallbacks (both disarmed only):**

- The controller goes back to stock if Solo-NG has heard no vehicle for `SWITCH_FALLBACK_S` (45 s).
- The Solo goes back to stock if no valid uplink frame (RC override or heartbeat) has arrived for 45 s.
- The Solo's heat guard returns it to stock at `HOT_STOP_C` (96 °C). A switch to Solo-NG is refused at `HOT_START_C`
  (93 °C) or more. The i.MX6 shuts itself down at 100 °C, and the bench Solo idles at 76 to 89 °C.

The Solo sends its CPU temperature down as `NAMED_VALUE_FLOAT` "CPU_TEMP" every 2 s. The HDMI OSD shows it under the
mode as `CPU xxC`: white below 85 °C, yellow below 93 °C, red from 93 °C.

Top-bar messages on the controller screen: "Switching to Solo", "Solo refused switch", "Solo not answering",
"ARMED: no switch".

## Install

Controller (PC on the controller's SoloLink, repo root):

```powershell
scripts\host\deploy-switch.cmd
```

Then on the controller (this edits `/etc/inittab` and `/etc/rc.local`; backups are `/etc/*.solo-openipc.bak`):

```sh
sh /opt/solo-openipc/install-boot-default.sh --switch
reboot
```

`--switch` puts the stock inittab lines back (pairing and runlevel 4), keeps the `rc.local` hook and sets
`BOOT_MODE=stock`. A plain `install-boot-default.sh` sets `BOOT_MODE=ng` (always Solo-NG, no stock pairing).

Solo (PC on the controller's SoloLink, Solo paired):

```powershell
scripts\host\deploy-solo.cmd
```

Then on the Solo, add the one `/etc/rc.local` line that starts `air_ctl.py` at boot (backup
`/etc/rc.local.solo-openipc.bak`):

```sh
sh /opt/solo-openipc/install-air-boot.sh          # --check to look, --undo to remove
```

Both sides need the same `CHANNEL`, `BANDWIDTH`, `LINK_ID` and key pair (`etc/openipc.conf` and `etc/air.conf`). CHANNEL is 6
(2.4 GHz) while both cards are the stock 2.4 GHz cards. In Solo mode the phone settings page (http://10.1.1.1/)
shows whether they match and copies them to the Solo (`settings-page.md`). A switch request carries the controller's
channel, link_id and `drone.key` md5, and the Solo answers `refused mismatch ...` when they differ.

## Logs

- Controller: `/log/solo-openipc/solo-ng-mode.log`, `mode_watch.log`, `boot.log`, `osd.log`. Stock video is in
  `/log/3dr-video.log` (`hdmi:` and `streamer:` lines).
- Solo: `/log/solo-openipc/air_ctl.log`, `start-air.log` (start and stop), `mav_serial.log`.

## Bench findings (2026-12-04)

- **Stock HDMI video didn't come back after a switch:** `hdmiout` hung at "Creating HDMI pipeline" with one thread in
  `futex_wait` and `/dev/mxc_vpu` open. The i.MX VPU library keeps a process-shared mutex in `/dev/shm/vss_shmem`. A
  decoder killed while holding it (our `gst-launch`, or `hdmiout` when `init 3` kills it) leaves it locked for good.
  `stop-video.sh` now waits for every VPU user to exit and removes `/dev/shm/vss_shmem` and `/dev/shm/sem.vss_lock`
  (`vpu_unlock` in `lib.sh`). The next decoder creates them fresh.
- **`stop-air.sh` crashed on the Solo** with a bash SIGSEGV, or a malloc assertion in `subst.c`, while scanning `/proc`
  with one `awk` per process. It happened at 84 °C too, not only when hot. Loops now save their child pid instead (no
  scan), and `air_ctl.py` reruns `stop-air.sh` until it writes its stopped marker. The root cause isn't known: a test that
  killed the stock capture and ran 1200 forks didn't reproduce it.
- **Pairing also uses A + B.** During stock pairing `mode_watch.py` sees the same hold, but it refuses because no Solo is
  paired yet. Pairing is unaffected.
- **Verified:** several round trips stock → Solo-NG → stock with A + B. Video, telemetry and sticks (49.6 to 50 Hz) worked
  in Solo-NG, and stock video, telemetry and pairing came back. The 45 s fallback and the heat guard both returned the
  Solo to stock.

## Undo

Controller: `sh /opt/solo-openipc/install-boot-default.sh --undo; reboot` (plain stock Open Solo).
Solo: `sh /opt/solo-openipc/install-air-boot.sh --undo` (stock boot; `air_ctl.py` no longer starts).
