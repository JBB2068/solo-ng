# Solo drone as the WFB-NG air unit

The 3DR Solo itself can be the air side of the link, instead of (or before) the Eachine Sphere Link: its i.MX6 encodes
the GoPro's HDMI feed, and its stock Wi-Fi card (Atheros AR93xx, `ath9k`) does monitor mode and injection. Test order:
stock 2.4 GHz cards on both ends first, then 5 GHz cards, then the Eachine VTX.

Files (staged in `target-solo/opt/solo-openipc/`, installed with `scripts\host\deploy-solo.cmd`):

| File | Role |
|---|---|
| `start-air.sh` / `stop-air.sh` | Switch the Solo to WFB-NG and back to stock SoloLink |
| `status-air.sh` | Mode, armed state, processes, last link stats |
| `uninstall-air.sh` | Stop, then delete `/opt/solo-openipc` and the logs |
| `bin/mav_serial.py` | Python 2.7: Pixhawk serial <-> WFB MAVLink, overrides -> stock `pixrc`, armed state |
| `etc/air.conf` | Channel, link id, ports, video size/bitrate, RC mapping |
| `bin/wfb_*` | The controller's static wfb-ng 25.01.2 binaries (`build/out/bin`), unchanged |
| `keys/drone.key` | Drone half of the controller's key pair (`config/keys/drone.key`, never committed) |

## The Solo (recon 2026-12-03, `recon/solo-recon.txt`)

- Open Solo 4.0.0, kernel `3.10.17-rt12`, EGLIBC 2.18 armhf, Python 2.7.3 (pyserial 2.7, pymavlink), BusyBox 1.21.1,
  GStreamer 0.10.36 with the Freescale `mfw_v4lsrc`, `mfw_ipucsc`, `vpuenc` (H.264 `codec=6`) elements. Pixhawk fw 4.7.3.
- Wi-Fi: `wlan0` = `168c:0030` AR93xx on `ath9k`, station mode to the controller (`wpa_supplicant`, `udhcpc`, 10.1.1.10).
  `iw list`: monitor supported, 2.4 GHz channels 1-11 only (no 5 GHz). Regdomain US.
- The static wfb-ng binaries run as-is (`wfb_keygen`, usage of `wfb_rx`/`wfb_tx`/`wfb_tx_cmd`, version 25.01.2-ec936d51),
  same md5 as `build/out/bin/BUILDINFO.txt`. No rebuild needed; `wfb_tx` needs `-Q` (kernel 3.10).
- Stock link services, all `respawn` in runlevel 4 only (`/etc/inittab`); runlevel 3 = not paired:

| Process | What it does |
|---|---|
| `pair_solo.py` (runlevels 3-5) | Associates to the controller, then `init 4` once it answers on UDP 5501 |
| `telem_forwarder` | Pixhawk `/dev/ttymxc1` 921600 8N1 RTS/CTS <-> controller UDP 14550 |
| `pixrc` | RC packets on UDP 5005 (from `rcSourceIps=10.1.1.1,127.0.0.1`) -> DSM on `/dev/ttymxc2` 115200 -> Pixhawk RC in. Fails safe after `rcTimeoutUS=400000` |
| `vidlaunch` | `mfw_v4lsrc ! capsfilter ! mfw_ipucsc ! vpuenc ! rtph264pay ! udpsink host=10.1.1.1`, 0.8-1.8 Mbps 24 fps |
| `run_shotmanager.sh`, `dataflash_logger`, `rssi_send`, `dataFlashMAVLink-to-artoo.py` | Smart shots, logs, RSSI to the controller |

## Data flow in air mode

```
GoPro HDMI -> mfw_v4lsrc -> mfw_ipucsc -> vpuenc (H.264) -> rtph264pay -> 127.0.0.1:5602 -> wfb_tx -p 0   (video)
Pixhawk ttymxc1 <-> mav_serial.py -> 127.0.0.1:14550 -> wfb_tx -p 16                                      (telemetry)
wfb_rx -p 144 -> 127.0.0.1:14551 -> mav_serial.py -+- RC_CHANNELS_OVERRIDE -> 26-byte RC packet -> 127.0.0.1:5005
                                                   |                          -> pixrc -> ttymxc2 DSM -> Pixhawk RC in
                                                   +- everything else (GCS heartbeat, commands) -> ttymxc1
```

The radio ports, FEC and MCS match the controller's `etc/openipc.conf` (video 0, telemetry 16, uplink 144, MAVLink FEC 1/2
MCS 0). `CHANNEL` and `LINK_ID` must match too.

### Dataflash log (why the Solo would not arm)

The Solo's autopilot logs over MAVLink (`LOG_BACKEND_TYPE` includes 2). In stock mode the Solo's `dataflash_logger`
is the log client. In Solo-NG mode `mav_serial.py` owns the serial port, so nobody asked for the log, ArduPilot's
`logging_failed()` stayed true and pre-arm failed with "PreArm: Logging failed" (2026-12-09, Jon: "won't arm").
`mav_serial.py` is now the log client: about once a second, while no blocks arrive, it sends `REMOTE_LOG_BLOCK_STATUS`
seqno `START` (sysid 254, compid 46). It acks every `REMOTE_LOG_DATA_BLOCK` and writes the block at seqno * 200 to
`/log/dataflash/<N>.BIN` with `LASTLOG.TXT` (same layout as stock `dataflash_logger`; newest 100 kept, no writing below 100 MB free;
`DATAFLASH_*` in air.conf). The blocks never go down the radio link. No ArduPilot parameter change is needed.
Offline check: `scripts/target/test-dataflash-client.py`.

### How the sticks reach the Pixhawk (`RC_OUT`)

`RC_OUT=pixrc` (default): the controller already sends `RC_CHANNELS_OVERRIDE` at 50 Hz (`docs/rc-bridge.md`).
`mav_serial.py` checks each one (CRC, target sysid), turns it back into the stock packet
`<u64 ts_us><u16 seq><8 x u16>` in the STM32's slot order (throttle, roll, pitch, yaw, ch5, tilt, pause, paddle) and sends
it to the stock `pixrc`, which `start-air.sh` keeps running. So:

- the Pixhawk sees its normal RC input; **no ArduPilot parameter changes** are needed for sticks;
- if the radio link, the controller's bridge or `mav_serial.py` stops, no packets reach `pixrc`, which stops the DSM output
  after 400 ms and the Pixhawk runs its stock RC failsafe, exactly as when SoloLink drops;
- overrides are **not** also written to the serial port, so the vehicle is never controlled twice.

Mapping (`PIXRC_MAP="3 1 2 4 5 6 7 8"`) is the inverse of the controller's `RC_MAP="roll pitch throttle yaw mode tilt
ignore paddle"`. A slot whose override is "ignore"/"release" (65535/0) holds its last value (`PIXRC_DEFAULT` until the first
one: sticks 1500, ch5 1000, pause 1000, tilt 1500, paddle 500). The controller adds 1000 to the paddle, so `PIXRC_OFFSET`
removes it again. Flight-mode clicks on the controller arrive in slot 5; which Pixhawk channel that is after `pixrc` and
whether `FLTMODE_CH` uses it still has to be checked on the bench (watch `RC_CHANNELS` in the telemetry).

`RC_OUT=mavlink`: overrides go to the Pixhawk over the serial port and `pixrc` is not run; then the vehicle needs the
override/failsafe parameters in `docs/rc-bridge.md` (and has no RC input otherwise). Not the default for the stock Solo.

### Safety (nothing may pause the stick link while armed)

- `start-air.sh` pauses `telem_forwarder` (SIGSTOP; telemetry only), reads the Pixhawk heartbeat for up to 5 s and
  **refuses unless it reports disarmed**, because the switch drops the stock stick link for a few seconds.
- `stop-air.sh` **refuses while the last known state is armed** (kept even if heartbeats stop). There is no override. The
  `--revert` bench timer uses `stop-air.sh`, so it retries every 10 s and never cuts the sticks while armed.
- Every link process (`wfb_rx`, `wfb_tx`, `mav_serial.py`, `pixrc`, the video pipeline) runs in a restart loop.

### What start/stop change (runtime only)

`start-air.sh`: `init 3` (stops the runlevel-4 services above; also runs the rc3 start scripts not in rc4: `checknet`, which
reboots only if `wlan0` is missing, and `golden_to_system.sh`, which exits unless booted from the recovery partition),
SIGSTOPs `pair_solo.py` (so init does not respawn it), kills `wpa_supplicant` (command line saved) and `udhcpc`, puts `wlan0`
in monitor mode on `CHANNEL`, starts the processes above. `stop-air.sh`: stops them, `wlan0` back to managed, restarts
`wpa_supplicant`, resumes and kills `pair_solo.py` so init respawns a fresh one, which reconnects to the controller and
switches back to runlevel 4 itself. A reboot also restores stock. Nothing under `/etc` or `/usr` is edited, and nothing runs at
boot yet.

## Install / use / remove

To switch between stock and Solo-NG from the controller (hold A + B), see `solo-ng-switch.md`.

On the PC, joined to the **Solo's controller's** SoloLink (the stock controller paired with the Solo):

```powershell
scripts\host\deploy-solo.cmd
```

Copies the binaries, scripts and `config\keys\drone.key`, checks md5s, compiles `mav_serial.py`. An edited `etc/air.conf` on
the Solo is kept (new defaults land in `etc/air.conf.new`).

On the Solo (props off for bench tests). SSH drops when the card leaves station mode, so run it detached:

```sh
nohup /opt/solo-openipc/start-air.sh --revert 300 >/dev/null 2>&1 &   # back to stock after 5 min
/opt/solo-openipc/status-air.sh
/opt/solo-openipc/stop-air.sh
sh /opt/solo-openipc/uninstall-air.sh        # removes /opt/solo-openipc and /log/solo-openipc
```

Logs: `/log/solo-openipc/` (`start-air.log`, `mav_serial.log`, `wfb_*.log`, `gst-video.log`, `pixrc.log`); pixrc's own
stats stay in `/log/3dr-rc.log`.

### 2.4 GHz test with the stock cards

The controller's default `CHANNEL=161` is 5 GHz. For the stock cards set the **same 2.4 GHz channel on both**, e.g.
`CHANNEL=6` in the Solo's `etc/air.conf` and the controller's `etc/openipc.conf`. The controller card is in monitor mode for
video then, so the controller's own SoloLink AP is down (see `start-video.sh`).

## Kernel 3.10 quirks (found on the Solo, 2026-12-03)

1. **Repeat monitor channel ignored.** mac80211 remembers the last monitor channel and returns success without retuning
   when asked for the same one again, even after the card was back in managed mode on another channel. The card then
   stays on the old channel, "no HT". `start-air.sh` hops to channel 1 (or 6 / 149 / 157) first, then to `CHANNEL`, and
   checks `iw dev info`. **The controller's `start-video.sh` has the same exposure** (second start on the same channel
   after the AP ran elsewhere) and should get the same hop.
2. **Injected frames go out at the lowest rate.** 3.10 ignores wfb_tx's radiotap MCS (`-M`), so everything is sent at
   1 Mbps on 2.4 GHz (6 Mbps on 5 GHz): ~85 packets/s, most video dropped. `iw dev wlan0 set bitrates legacy-2.4 24`
   (`INJECT_RATE=24`) raised it to 500+ packets/s with 0 drops; an HT MCS mask has no effect. The mask is per interface,
   so telemetry also goes at 24 Mbps. `stop-air.sh` clears it (stock link back at MCS 7). The controller's uplink still
   injects at the lowest rate, which suits the RC uplink.
3. `vpuenc` stops at once (EOS, no output) when the capture is scaled to 1280x720; 1920x1080 encodes fine, so
   `VIDEO_WIDTH/HEIGHT` default to 1080p. `scripts/target/test-solo-video.sh` tries the pipelines without touching Wi-Fi.

## Status

- 2026-12-03: recon; binaries run on the Solo; `mav_serial.py` framing, CRC, armed parsing and override -> pixrc packet
  conversion checked on the Solo's Python 2.7 with pymavlink-built frames.
- Bench (props off, A8 Mini on HDMI in): `start-air.sh --revert 60` on channel 6 read "disarmed", went to runlevel 3,
  monitor ch 6 HT20, 24 Mbps mask. Video wfb_tx: ~480 KB/s in, ~820 KB/s injected (FEC 8/12), almost no drops.
  Telemetry: ~3.3 KB/s down. The revert timer ran `stop-air.sh`; the Solo re-paired with its stock controller and went
  back to runlevel 4 with pixrc/vidlaunch/telem_forwarder respawned. The first start with a broken baud table was
  refused by the armed check, as intended.
- Link test 2026-12-03 20:50-20:56 UTC, both on channel 6 (controller: one-off script, `start-video.sh --revert 240` with
  a manual channel hop + `start-rc.sh --radio-only`): the controller's stick overrides reached the Solo, were converted
  and accepted by pixrc (stick moves seen: yaw 1702, pitch 1637, tilt 1426->1518), RSSI -35..-50 dBm. **But only ~12 of
  50 overrides/s arrived** (gaps up to ~540 ms); pixrc entered RC failsafe 4 times in 4 min. Likely cause: the
  controller's uplink is injected at 1 Mbps (quirk 2) while the Solo's video occupies the channel. Next: a legacy rate mask
  on the controller (e.g. 6-12 Mbps) and retest.
- Link tests 2-6 (same evening, `linktest2..6.sh` on the controller, runtime changes only):
  - "No Video Link / No Telemetry" on HDMI was the controller's stock NAT rule, see below. With the loopback bypass the
    telemetry showed on the HDMI OSD (test 6: ~13 telemetry datagrams/s in, ~90 MAVLink frames/s to the screen).
  - Sticks reached the Solo at up to 28 Hz. The controller's uplink `wfb_tx` still can't keep up (its UDP input queue stays
    full and drops), even with a 12 Mbps legacy rate mask on the controller. Open.
  - Video over the air with the NAT bypass: not tested yet.
  - Solo: in 4 of 8 runs new BusyBox processes crashed or hung around the switch-back (sh segfault, `grep` "realloc():
    invalid next size", a hung `ps | grep`), so `stop-air.sh` did not finish and the Solo stayed in WFB-NG mode until
    power-cycled. The link processes (wfb, `mav_serial.py`, `pixrc`) kept running, which is the safe direction for the sticks.
    **Cause (found 2026-12-04):** `init 3` kills the stock `vidlaunch`, whose capture sometimes gets stuck in the
    kernel (D state; `mxc_v4l_dqueue() interrupt received`, `CSI stop timeout` in dmesg). BusyBox `ps` reads every
    `/proc/PID/cmdline` and blocks forever on such a process, so every `ps | grep` in the scripts hung (the "crashes" were
    the pipelines being torn down). `scripts/target/solo-watchdog.py` (busybox md5, "can a new shell run grep", D-state
    processes every 5 s) showed the rest of the system healthy throughout. Fix: `pids_of` now matches
    `/proc/PID/comm` and reads a command line only for `python` processes (`pids_of_py`); no script uses `ps` any more.
    The revert timer also retries until `stop-air.sh` writes `/var/run/solo-openipc-air.stopped`, and `stop-air.sh`
    logs each step synced to disk.
- **Test 7 (2026-12-04 04:32 UTC, Solo clock), first full run** with the fixes and the controller's loopback NAT bypass:
  sticks at **49.8 of 50 Hz** at the Solo for the whole run (the earlier uplink choking was the controller NAT problem);
  video ~450 packets/s (~4 Mbps) out of the controller's `wfb_rx` into GStreamer, decoder up at 1280x720; telemetry ~13
  datagrams/s to the bridge, OSD and STM32 screen; clean revert to stock. `gst-video` segfaulted twice at start (capture
  still held by the stuck stock `vidlaunch`) and came up on the third try thanks to the restart loop.
- Controller uplink alone on a quiet channel (`injtest.sh`): ~41 packets/s in, every one injected (FEC 1/2), 0 drops, at
  1 Mbps and at 12 Mbps. So the controller's rate mask is optional.

## Controller-side fixes found with the Solo (for the controller's scripts)

1. **Stock NAT eats loopback UDP in OpenIPC mode.** `/etc/network/interfaces` adds
   `iptables -t nat -A POSTROUTING -j MASQUERADE` (no interface). While `wlan0-ap` (10.1.1.1) exists that is harmless, but
   once `start-video.sh` removes it there is no address for MASQUERADE to use on `lo`, so every *new* loopback UDP flow is
   dropped (`sendto` returns EPERM): wfb_rx's output never reaches GStreamer (5600), the bridge (14600) or the OSD. Fix
   (proved): `iptables -t nat -I POSTROUTING 1 -o lo -j RETURN` in `start-video.sh`, removed again in `stop-video.sh`.
2. **No DHCP after switching back.** The re-created `wlan0-ap` came back without 10.1.1.1 and dnsmasq
   (`interface=wlan0-ap`) does not serve the new interface. Fix (proved): after hostapd is up,
   `ip addr add 10.1.1.1/24 dev wlan0-ap` if missing, then `/etc/init.d/dnsmasq restart`.
3. Channel hop before setting the monitor channel and a legacy rate mask for injection (kernel 3.10 quirks 1 and 2 above).