# Phase 4: stick → MAVLink RC bridge and screen telemetry

Files (staged in `target-root/opt/solo-openipc/`, deployed with `scripts\host\deploy-rc.cmd`):

| File | Role |
|---|---|
| `bin/rc_bridge.py` | Python 2.7 daemon: sticks/buttons → `RC_CHANNELS_OVERRIDE` + GCS `HEARTBEAT`; downlink MAVLink → stock screen |
| `start-rc.sh` / `stop-rc.sh` | Start/stop the bridge, the uplink `wfb_tx` and the telemetry `wfb_rx` |
| `etc/openipc.conf` | "MAVLink link" section: ports, rate, channel map, trims, mode buttons |
| `test-rc-bridge.sh` | Bench test without radio (from `scripts/target/`) |

## Data flow

```
STM32 --ttymxc1--> stock stm32 daemon --UDP 127.0.0.1:5005--(iptables DNAT)--> 127.0.0.1:15005
                                       --TCP 5016 button events-------------> rc_bridge.py
rc_bridge.py --RC_CHANNELS_OVERRIDE 50 Hz + HEARTBEAT 1 Hz--> 127.0.0.1:14560 --> wfb_tx -p 144 (MCS 0, FEC 1/2)
wfb_rx -p 16 --> 127.0.0.1:14600 --> rc_bridge.py --MAVLink v1--> 127.0.0.1:5015 --> stm32 daemon --> STM32 screen
```

### The C stick sender, `rc_tx` (since 2026-12-18, `RC_SENDER=c`, the default)

```
127.0.0.1:15005 --> rc_tx (C, SCHED_FIFO 40, memory locked) --RC_CHANNELS_OVERRIDE--> 127.0.0.1:14560 --> wfb_tx
                      |  every stick frame, unchanged --> 127.0.0.1:15007 --> rc_bridge.py (menu, activity)
                      '<-- channel plan, on change and every 0.5 s -- 127.0.0.1:15008 <-- rc_bridge.py
```

Why: on 2026-12-18 Jon's 6-inch copter went to RTL ("Radio Failsafe") at 32 m. Bench tests with the
props off found the sticks pausing up to 1.4 s, always inside `rc_bridge.py`'s main loop, waiting
on the controller's flash: the flight-log (`.tlog`) writes and `last_pos.py`'s `fsync` (every 3 s
armed, 60 s idle), worse while the DVR writes too. Both now write on threads of their own, and the
sticks no longer go out from that loop at all: `bin/rc_tx` (`build/rc_tx/rc_tx.c`) does only the
stick path and never touches storage. `rc_bridge.py` still decides what the channels are made of
(`RC_MAP`, trim, scale, reverse, the mode slot, button-held channels, the HDMI menu centring roll and
pitch) and sends that as a plan; `rc_tx` keeps the last plan if the bridge stalls or restarts.
`build/rc_tx/test_rc_tx.py` checks its overrides against `RcMapper.channels()` frame by frame.
`RC_SENDER=python` puts the old path back. Status: `/var/run/solo-openipc-rctx.status`
(`gap_max_ms` is the longest time between two overrides), log `rc_tx.log`.

### Busy flash and the radio programs (`run_logged`, 2026-12-18)

With the overrides leaving the controller every 10 ms, the radio still dropped them in bursts
when the eMMC was busy (ext3 commits every 5 s, the DVR recording). `wfb_tx` is
single-threaded and writes a stats line to its log every second; written straight to `/log`,
that write could wait up to a second, `wfb_tx` read no stick packets meanwhile, then sent the
backlog at once into its 8-packet queue (`UPLINK_TXQLEN`) and dropped most of it. `lib.sh`
`run_logged` starts each wfb program with its output through a pipe to `cat`, so only `cat`
waits on the flash; the pid file still names the wfb program. Bench with recording-like writes:
5 drop seconds in 240 s before, none in 300 s after. Changing the `/log` mount (`commit=60`,
`barrier=0`, `commit=1`) did not help.

### Why the DNAT trick

The stock `stm32` daemon keeps owning `/dev/ttymxc1`, so the screen, buttons and calibration keep working. It sends each
RC frame (26 bytes: `<u64 ts_us><u16 seq><8 x u16>`, about 50 Hz) only to the IP in `/var/run/solo.ip` on UDP 5005. It polls
that file once a second until it exists, then keeps the IP until the daemon restarts (OpenSolo `flightcode/stm32/stm32.cpp`,
`RC.cpp`). It is also bound to `*:5005` itself, so nothing else can listen on 5005. `start-rc.sh` therefore:

1. adds `iptables -t nat -I OUTPUT -o lo -p udp -d 127.0.0.1 --dport 5005 -j DNAT --to-destination 127.0.0.1:15005`, then
2. writes `127.0.0.1` to `/var/run/solo.ip` (tmpfs).

Both are runtime only; nothing under `/etc` changes. `stop-rc.sh` removes both. The daemon stays pointed at 127.0.0.1
until it restarts, which is harmless (frames land on its own unread socket), but a real Solo would not get RC until then.
So going back to stock mode needs `stop-rc.sh --restart-stm32` (init respawns `stm32`) or a reboot.

### STM32 channel order (OpenSolo `artoo/src/dsm.cpp`, `io.h`)

| Index | Meaning | Range |
|---|---|---|
| 0 | throttle | 1000-2000, **spring-centred at 1500** |
| 1 | roll | 1000-2000 |
| 2 | pitch | 1000-2000 |
| 3 | yaw | 1000-2000 |
| 4 | unused | 1000 |
| 5 | camera tilt target (STM32 camera control) | ~1000-1520 |
| 6 | Pause long-hold toggle (OpenSolo mod) | 1000/2000 |
| 7 | tilt paddle | 0-1000 (bridge adds 1000) |

If a flight stick reads invalid the STM32 stops sending frames on purpose; the bridge then stops overriding after
`RC_STALE_MS` (300 ms) and keeps the GCS heartbeat going, so the vehicle's override timeout takes over.

### Default output mapping (`RC_MAP`)

`roll pitch throttle yaw mode tilt ignore paddle` → ArduPilot default AETR: ch1 roll, ch2 pitch, ch3 throttle, ch4 yaw,
ch5 flight mode, ch6 camera tilt, ch7 not overridden, ch8 paddle. `RC_REVERSE`, `RC_TRIM` (µs) and `RC_SCALE` (% travel)
are per output channel, clamped to `RC_MIN`..`RC_MAX`.

**Pitch direction on a Solo: open, Jon is testing it.** Jon's controllers have `RC_REVERSE=2`, the package default is none.
Solo mode passes the STM32's pitch value through as it is, to the same Cube input
with `RC2_REVERSED` 0, so the two modes now send opposite values on Jon's controllers. In Mission Planner's Radio Calibration the **pitch bar is meant
to move opposite to the stick** (stick forward = below 1500); that is expected
(<https://ardupilot.org/planner/docs/common-radio-control-calibration.html>).

Other button actions (2026-12-14, Jon): besides a flight mode or slot, any trigger can be `GEAR_UP` / `GEAR_DOWN`
(MAV_CMD_AIRFRAME_CONFIGURATION), `GRIPPER_OPEN` / `GRIPPER_CLOSE` (MAV_CMD_DO_GRIPPER), `GIMBAL_LOCK` (toggles
DO_MOUNT_CONTROL retract / RC targeting), `SERVO5_LOW` .. `SERVO10_HIGH` (DO_SET_SERVO 1000 / 1500 / 2000) or
`RC5_LOW` .. `RC8_HIGH` (that RC override channel held at 1000 / 1500 / 2000 until another button changes it, for
RCn_OPTION switches). Same list for planes (`PLANE_MODE_BUTTONS`).

Flight mode buttons (`MODE_BUTTONS`): Fly, Home (`rtl`), Pause (`loiter`), A and B each have three triggers, read from the
STM32's button events (OpenSolo `artoo/src/button.h`):

| Trigger | Button | Fires |
|---|---|---|
| `press` | click, released within 0.5 s (ClickRelease, event 2) | on release |
| `short` | held more than 0.5 s (ShortHold, 3) and released before 2.7 s | on release (Release, 1) |
| `long` | held 2.7 s (LongHold, 5) | while still held |

Each trigger picks an ArduCopter mode, sent as `COMMAND_LONG` `MAV_CMD_DO_SET_MODE` (176, param1 = 1 custom mode, param2 =
mode number) every 0.25 s until the vehicle's `HEARTBEAT` shows it, for up to 2 s. The STM32 top bar shows the mode name,
or "No vehicle" / "LAND refused" / "LAND failed". With any named mode configured, the STM32's own mode commands (`SET_MODE`,
`DO_SET_MODE`) are dropped, so one press can't send two modes. A value `slot1`..`slot6` (or the old `fly:1` style)
instead picks a FLTMODE slot on the `mode` channel (`MODE_PWM` band centre). Until a slot is picked ch5 is "ignore"
(65535), so starting the bridge never changes the vehicle's mode.

Default: `fly.press:LOITER rtl.press:RTL loiter.press:BRAKE` (as on the stock Solo). The phone settings page lists the
ArduCopter modes for every button and trigger.
### Screen telemetry

**UDP 5015 is not raw MAVLink.** The stm32 daemon reads it as SoloLink `LinkPacket`s (OpenSolo `util/link_packet.h`): a
56-byte header `<5 x u64 timestamps (tf_recv, tf_send, tc_recv, tc_send, stm_recv)><u32 seq><u32 data1 = payload
bytes><u32 data2><u32 data3>` followed by back-to-back MAVLink v1 frames (max 1444 bytes). Without the header it logs
"pkt: Got a bad mavlink packet in the LinkPacket" in `/log/3dr-stm32.log` and drops the datagram. The bridge adds it.

Downlink datagrams are re-framed (frames may be split across datagrams). v1 frames pass through. With screen firmware 4.1.0
or newer (`/STM_VERSION`) v2 frames pass through too; the bridge reads its own v1 copy of the few messages it needs (armed,
mode, acks), so it works the same with both. Older screen firmware only accepts
v1 (`0xFE`), so for it v2 frames are converted to v1 when the id is < 256 and in the stock pymavlink `ardupilotmega` dialect
(166 messages on Open Solo 4.0.0, 190 on 4.1.0; CRC re-computed, zero-trimmed payloads padded, extension fields dropped). Signed or unknown v2 frames are
dropped and counted (`v2_drop`). `MAV_GCS_FWD="host:port"` also copies the raw downlink elsewhere. MAVLink the STM32 sends
back (none seen so far) is passed up the uplink.

A vehicle HEARTBEAT on 5015 also counts as "link connected" for the STM32, which pauses the 10-minute idle power-off.

### Idle screen (Solo-NG mode only)

The STM32 draws fixed screens only (splash, lockout, pairing, gimbal, Waiting for Solo, pre-flight/arming, telemetry,
updater). Without reflashing, the only honest resting screen is the pre-flight one. With `IDLE_SCREEN=1` the bridge, while no
real vehicle is heard, sends the STM32 a **disarmed** vehicle presence once a second (HEARTBEAT quad/ArduPilot/STABILIZE/
STANDBY, SYS_STATUS battery unknown, EKF_STATUS_REPORT all good) and sets the top-bar shot text to `IDLE_TEXT`
("Solo-NG GS") over TCP 5016 every 5 s. Jon confirmed the idle screen on 2026-12-02 (then reading "OpenIPC GS",
the name before the Solo-NG rebrand).

- A real vehicle HEARTBEAT (sysid `TARGET_SYSID`, type not GCS) stops the fake at once.
- After a **disarmed** real vehicle goes quiet, idle returns after `IDLE_AFTER_LOSS_S` (10 s). After an **armed** vehicle is
  lost it never returns (until the bridge restarts), so "Signal Lost" / "Waiting for Solo" stays visible.
- MAVLink the STM32 sends back (e.g. an arm request on a Fly hold) is only passed to the uplink while a real vehicle is
  heard; during idle it is dropped (`stm32_up_dropped`).
- Side effect: the STM32's 10-minute idle power-off is paused while the idle screen shows. Since the bridge runs at every
  boot (`docs/boot-default.md`), `IDLE_SLEEP_MIN` (10) stops the idle screen after that long with no vehicle, button or
  stick movement, so the STM32's own power-off runs again; any input wakes it (`idle_sleep` in the status file).
- Checked with `test-idle-screen.sh`: idle 1 with no vehicle, 0 while a disarmed vehicle is heard, 1 again ~10 s after it
  stops, 0 while an armed vehicle is heard and still 0 25 s after it stops.

## Zoom wheel (SIYI camera)

The thumbwheel between Preset 1 and Preset 2 zooms ArduPilot's camera (Jon, 2026-12-08). The STM32 calls it the
"gimbal rate" input and uses it only for the speed of the preset sweeps. It is not an RC channel; the `stm32` daemon
reports it 0-1000 in its input reports on TCP 5021 (msg 2003).
- The wheel's position is the zoom: `MAV_CMD_SET_CAMERA_ZOOM` (531), `ZOOM_TYPE_RANGE`, 0 % = widest, 100 % = full
  zoom, to the autopilot. ArduPilot passes it to the camera (SIYI: `MNT1_TYPE 8`, `CAM1_TYPE 4`).
  Turn it round with `ZOOM_REVERSE=1`; turn it off with `ZOOM_WHEEL=0`.
- Sent on 2 % of wheel movement, at most 5 a second, then shown as "Zoom NN%" in the top bar. The wheel's position is
  sent again whenever the vehicle reappears.
- Not while the HDMI menu is open. "No zoom camera" / "Zoom refused" if ArduPilot
  says no (said once).
- Side effect (firmware): the wheel still sets the STM32's preset sweep speed.
- Lag: the stock `stm32` daemon passes on one input report a second (`new InputReport(port, 1)` in `stm32.cpp`,
  hard-coded), so the zoom follows the wheel up to ~1 s late. Faster would need the wheel on a host message of
  our own (firmware); not on an RC channel, since ch5 is the flight mode channel in stock Solo mode.
- Checked 2026-12-08 in stock mode: reports arrive on TCP 5021, wheel read 564 / 1000.
- **Stock Solo mode too** (Jon, 2026-12-08). There, `bin/mode_watch.py` (StockZoom) does the same while a Solo is
  paired. It uses the same settings and the same command, with no top-bar message because shotmanager owns the top bar.
  Stock SoloLink gives us no uplink port of our own. Instead, `telem_ctrl` forwards to the Solo anything that arrives on
  its per-destination sockets (stm32, tlog, app; `sololink/flightcode/telem_ctrl`). So the command goes to the oldest
  of those sockets, found from `/proc/<telem_ctrl>/fd` and `/proc/net/udp`, skipping `telemDestPort` 14550 and
  re-checked every 30 s. On the bench it found port 42444. In Solo-NG mode mode_watch drops the input-report
  connection; rc_bridge.py reads it then.

## Fly hold, Pause and the kill switch (screen instructions)

The controller screen says "Hold Fly to start motors / to take off / to land".
For the kill switch it says to hold A + B + Pause. The STM32 sends these as
COMMAND_LONGs to the Solo's companion computer: target component 250,
`MAV_CMD_SOLO_BTN_FLY_CLICK/FLY_HOLD/PAUSE_CLICK` (42001-42003) and
`COMPONENT_ARM_DISARM`. Stock shotmanager handled them. In WFB-NG mode nothing
did, so the instructions on the screen did nothing (2026-12-08).

rc_bridge.py now acts on them with standard commands to the autopilot:

| STM32 sends | Vehicle state | rc_bridge sends |
|---|---|---|
| Fly hold | disarmed | `COMPONENT_ARM_DISARM` arm. The top bar says "Arming refused" if it fails, and ArduPilot's PreArm text explains why. |
| Fly hold | armed, landed (HEARTBEAT `system_status` STANDBY) | `DO_SET_MODE` LOITER, then `NAV_TAKEOFF` (param7 = the STM32's takeoff altitude, else 3 m) until it is acked, for up to 4 s |
| Fly hold | flying | `DO_SET_MODE` LAND, as on the stock Solo (Jon, 2026-12-08: "make it work just like a Solo") |
| Fly click | any | LOITER. Fly is not configurable in `MODE_BUTTONS` (Jon, 2026-12-08): `fly.*` entries and LAND on any button are skipped with a log line, and the menu and phone page no longer offer them |
| Pause click (the STM32 sends it only in flight) | flying | BRAKE, only when `MODE_BUTTONS` doesn't map Pause (by default it does: `loiter.press:BRAKE`). Either way, a Pause Brake goes on to LOITER 2.5 s after the vehicle is in Brake, as the stock Solo's pause does, unless another mode was chosen meanwhile |
| arm / disarm, kill switch force disarm (param2 21196) | any | the same frame, retargeted from component 250 to `TARGET_COMPID` |

ArduCopter disarms by itself about 10 s after arming if it hasn't taken off
(`DISARM_DELAY`). So the sequence is: hold Fly to arm, then hold Fly again
within 10 s to take off. This is the same as stock.

## Vehicle (ArduPilot) settings

| Parameter | Value | Why |
|---|---|---|
| `SYSID_MYGCS` | 255 | Overrides and the GCS heartbeat come from sysid 255 (`GCS_SYSID`). Newer firmware may rename this parameter; check yours |
| `RC_OVERRIDE_TIME` | 1.0 (s) | Overrides expire 1 s after the last packet (default 3 s) |
| `FS_GCS_ENABLE` | 1 (RTL; other actions depend on firmware version) | GCS failsafe when the bridge's heartbeat stops |
| `FS_GCS_TIMEOUT` | 3 (s), where the parameter exists | |
| `FS_THR_ENABLE` | 1 | With no RC receiver, expired overrides look like RC loss |
| `FLTMODE_CH` | 5 | ch5 carries the button-selected mode |
| `FLTMODE1..6` | e.g. Loiter, AltHold, PosHold, Brake, Land, RTL | **Only altitude-holding modes**: the Solo throttle stick is spring-centred, so 1500 means "hold altitude". In Stabilize/Acro it would mean half throttle |
| `ARMING_RUDDER` | 2 | Arm/disarm with throttle full down + yaw right/left |
| `RCMAP_*` | defaults (1 roll, 2 pitch, 3 throttle, 4 yaw) | matches `RC_MAP` |
| `RC6_OPTION` | 213 (Mount Pitch), with `MNT1_RC_RATE` 0 (angle), `RC6_MIN` 1000, `RC6_MAX` 1520, `MNT1_PITCH_MIN` -90, `MNT1_PITCH_MAX` 0 | ch6 is the STM32's camera angle (1000 = straight down, 1520 = level). The tilt paddle and the Preset 1 / 2 buttons both drive it, so with this setting the presets work on any ArduPilot mount (SIYI included) as on the stock Solo. The 3DR gimbal reads ch6 itself. **Suggested, not yet checked on the vehicle** |

Air unit (OpenIPC telemetry on the Sphere Link): telemetry must be enabled in both directions (`one_way=false` or the
equivalent in `wfb.yaml`), with radio ports matching `MAV_RX_RADIO_PORT=16` (drone → GS) and `MAV_TX_RADIO_PORT=144`
(GS → drone), the same `link_id` and key pair as video, and the FC serial port set to MAVLink (1 or 2; v2 is converted).
**Not yet checked against a real Sphere Link.**

## Bench results (2026-12-02, Open Solo 4.0.0, no vehicle, stock 2.4 GHz card)

- RC capture: 332 frames in ~7 s from the stock daemon via the DNAT (~47-50 Hz). At rest: `[1500, 1500, 1499, 1500, 1000, 1451, 2000, 500]`.
- `test-rc-bridge.sh`: 251 `RC_CHANNELS_OVERRIDE` + 5 `HEARTBEAT` in 5.0 s (**50.1 Hz**), decoded by the stock pymavlink with
  0 CRC errors, sysid 255 / compid 190 → target 1/1. Channels `[1500, 1499, 1500, 1500, 65535, 1451, 65535, 1500]`.
  v2→v1 conversion of SYS_STATUS split over two datagrams decodes correctly. Fake vehicle (v1 + v2 heartbeats, SYS_STATUS,
  GPS_RAW_INT, GLOBAL_POSITION_INT, VFR_HUD): 150 frames forwarded to 5015, 15 converted from v2, 0 dropped.
- `test-rc-radio.sh` (mon0 beside the AP, test keys): uplink `wfb_tx -Q` took 51 packets/s from the bridge
  (50 overrides + 1 heartbeat) and injected 103/s (FEC 1/2), 0 dropped. Telemetry `wfb_rx` bound to mon0 and stayed up.
  AP and SSH stayed up.

- **Buttons (Jon clicking):** Fly → slot 1, A → 2, B → 3, Pause → 4 (ch5 1555 µs). RTL was not clicked (untested).
- **Screen (Jon watching, after the LinkPacket fix):** with `SECS=120 sh /opt/solo-openipc/test-rc-bridge.sh` (disarmed first
  minute, "armed" second minute, EKF_STATUS_REPORT all good) the controller screen showed telemetry, then "Signal Lost"
  when the fake vehicle stopped while armed, then "Waiting for Solo". The first two runs (raw MAVLink to 5015) never left
  "Waiting for Solo". The HDMI "Please wait, booting" image is the stock splash, unrelated.

### Still to check

1. RTL click → slot 6 (not clicked in the bench test).
2. **Exit gate (needs the WLE200NX and an ArduPilot vehicle):** sticks move the RC bars in Mission Planner, and stopping
   the bridge or cutting the link triggers the GCS failsafe within `FS_GCS_TIMEOUT`.
