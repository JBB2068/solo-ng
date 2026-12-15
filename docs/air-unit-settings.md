# Air unit (Eachine Sphere Link VTX) settings for the Artoo ground station

Status: **ready on paper, not yet tested over the air.** The ground side is checked on the bench (`PROGRESS.md`); the air-unit
values below come from the current OpenIPC firmware defaults (`general/package/wifibroadcast-ng/files/wfb.yaml` and the
`wifibroadcast` init script in github.com/OpenIPC/firmware, read 2026-12-03). The Sphere Link's own firmware may differ:
**read the unit's files first** (step 1 below) and change only the values listed here.

The unit must run **OpenIPC firmware with WFB-NG**, not RubyFPV (a different radio protocol). It uses an RTL8812AU radio;
the ground side is the AR9280 (WLE200NX), which receives it fine as long as LDPC is off.

For the full step-by-step bench and first-flight procedure see `docs/first-flight-checklist.md`.
To flash a Sphere Link camera from stock firmware to OpenIPC `wfbng`, see `docs/camera-flash.md` (`scripts/host/flash-camera.ps1`).

## 1. What must match the ground station

| Setting | Air unit | Artoo (`openipc.conf`, or the phone page) | Why |
|---|---|---|---|
| Codec | **H.264** (`video0.codec h264`) | hardware `vpudec` | the i.MX6 VPU cannot decode H.265 |
| Size / fps | **1280x720@30** first, 720p60 or 1080p30 later | — | verified on Artoo: 720p60 8 Mbps 896/900 frames, 1080p30 12 Mbps 449/450; 1080p60 is beyond the VPU |
| Bitrate | **4096 kbps** first (`video0.bitrate`) | — | fits MCS 1 with FEC 8/12 with room to spare; raise later (table in section 5) |
| Channel | **161** (5805 MHz), width **20** | `CHANNEL=161`, `BANDWIDTH=HT20` | same channel and width on both ends |
| `link_id` | **7669206** (OpenIPC default) | `LINK_ID=7669206` | part of every WFB channel id |
| Keys | `/etc/drone.key` = our `config/keys/drone.key` | `/opt/solo-openipc/keys/gs.key` (OpenIPC default, md5 `24767056...`) | one pair; replacing one side means replacing both |
| Video radio port | default (0) | `VIDEO_RADIO_PORT=0` | OpenIPC's video `wfb_tx` passes no `-p` |
| MCS | **1** for the first test (`broadcast.mcs_index`; OpenIPC default is 2) | — | lower MCS = more range; the ground reads whatever is sent |
| FEC | 8/12 (default) | not needed | wfb-ng sends FEC settings in its session packets |
| STBC / LDPC | **0 / 0** (default) | — | the AR9280 cannot receive LDPC |
| Telemetry router | **`mavfwd`** (OpenIPC default is `msposd`) | — | **msposd only sends FC telemetry down; it never reads the uplink, so the RC overrides would not reach the flight controller.** mavfwd passes both ways |
| Telemetry radio ports | 16 air->ground, 144 ground->air (fixed in the init script) | `MAV_RX_RADIO_PORT=16`, `MAV_TX_RADIO_PORT=144` | already match |
| Telemetry serial | `telemetry.serial` (default `ttyS2`), 115200 baud | — | wire it to an FC UART set to MAVLink 2 at 115200 (section 4) |
| wfb-ng version | check `wfb_tx` on the unit | ours is **25.01.2** | the session packet format must be compatible; if the unit is much older, rebuild ours with `WFB_REF=<tag>` |

## 2. Reach the unit and back it up

OpenIPC defaults: user `root`, password `12345` (change it), address `192.168.1.10` on its Ethernet/USB-Ethernet port. Check
the Sphere Link manual for its own address and port.

```sh
ssh root@192.168.1.10
cat /etc/os-release; wfb_tx --help 2>&1 | head -n 3       # firmware and wfb-ng version
cat /etc/wfb.yaml 2>/dev/null || cat /etc/wfb.conf        # radio settings (newer / older firmware)
cli -g .video0                                             # current video settings
mkdir -p /root/backup && cp /etc/wfb.yaml /etc/majestic.yaml /etc/drone.key /root/backup/ 2>/dev/null
```

Copy those originals into `config/air-unit/` in this repo for reference (**not** `drone.key`: `config/keys/` and
`*.key` are gitignored).

## 3. Apply the settings

Newer firmware (`/etc/wfb.yaml`, the layout `wireless:` / `broadcast:` / `telemetry:`). OpenIPC ships `yaml-cli`; if
your build lacks it, edit the file with `vi` and change only these values:

```sh
yaml-cli -i /etc/wfb.yaml -s .wireless.channel 161
yaml-cli -i /etc/wfb.yaml -s .wireless.width 20
yaml-cli -i /etc/wfb.yaml -s .broadcast.mcs_index 1
yaml-cli -i /etc/wfb.yaml -s .broadcast.stbc 0
yaml-cli -i /etc/wfb.yaml -s .broadcast.ldpc 0
yaml-cli -i /etc/wfb.yaml -s .broadcast.link_id 7669206
yaml-cli -i /etc/wfb.yaml -s .telemetry.router mavfwd
yaml-cli -i /etc/wfb.yaml -s .telemetry.serial ttyS2      # the UART wired to the FC
cat /etc/wfb.yaml
```

Older firmware (`/etc/wfb.conf`): `channel=161`, `bandwidth=20`, `mcs_index=1`, `stbc=0`, `ldpc=0`, `link_id=7669206`,
`stream=0`, and for telemetry `router=mavfwd` (in `/etc/telemetry.conf` on some builds), serial port and `baud=115200`.

`wireless.txpower`: the init script turns it into `iw ... txpower fixed` (RTL8812AU driver: value x -100). Leave the
first-boot value for flight; **for bench tests with both ends on one table, lower it** (and never power the unit without
its antenna).

Video (majestic):

```sh
cli -s .video0.codec h264
cli -s .video0.size 1280x720
cli -s .video0.fps 30
cli -s .video0.bitrate 4096
cli -s .video0.rcMode cbr
cli -s .video0.gopSize 1          # 1 s keyframes: fast recovery after loss
killall -1 majestic               # reload
```

Keys (from the PC, repo root), then reboot the unit:

```sh
scp config/keys/drone.key root@192.168.1.10:/etc/drone.key
ssh root@192.168.1.10 'md5sum /etc/drone.key; reboot'     # expect 24767056dc165963fe6db7794aee12cd
```

The phone page (`http://10.1.1.1`, "Air unit" section) shows the same snippet with the channel and link_id the
controller currently uses, and can download `drone.key` if you ever generate a new pair on the controller.

## 4. Flight controller (ArduPilot)

Air unit UART (`ttyS2` by default) TX -> FC RX, RX -> FC TX, GND -> GND (3.3 V logic).

| Parameter | Value | |
|---|---|---|
| `SERIALn_PROTOCOL` | 2 (MAVLink 2) | `n` = the FC UART wired to the air unit. v2 is converted for the controller screen |
| `SERIALn_BAUD` | 115 | mavfwd runs at 115200 |
| `SRn_*` stream rates | `SRn_EXT_STAT` 2, `SRn_POSITION` 3, `SRn_EXTRA1` 4, `SRn_EXTRA2` 4, `SRn_RAW_SENS` 0, `SRn_RC_CHAN` 0 | keep the downlink small: battery, GPS, position, attitude, HUD |
| `SYSID_MYGCS` | 255 | overrides come from sysid 255 (newer firmware may rename it) |
| `RC_OVERRIDE_TIME` | 1.0 | overrides expire 1 s after the last packet |
| `FS_GCS_ENABLE` | 1 (RTL) | `FS_GCS_TIMEOUT` 3 where the parameter exists |
| `FS_THR_ENABLE` | 1 | expired overrides look like RC loss |
| `FLTMODE_CH` / `FLTMODE1..6` | 5 / altitude-holding modes only (e.g. Loiter, AltHold, PosHold, Brake, Land, RTL) | the Solo throttle stick springs to centre |
| `ARMING_RUDDER` | 2 | arm/disarm with throttle down + yaw |

Full RC bridge details: `docs/rc-bridge.md`.

## 5. Bitrate / MCS ladder (20 MHz, FEC 8/12)

Usable video rate is roughly PHY rate x 8/12 minus ~15 % overhead. Raise one step at a time and watch `LOST` on the OSD.

| MCS | PHY (long GI) | ~usable | Suggested video |
|---|---|---|---|
| 1 | 13 Mbps | ~7 Mbps | 720p30 at 4 Mbps (first test), 720p60 at 6 Mbps |
| 2 | 19.5 Mbps | ~11 Mbps | 720p60 at 8 Mbps, 1080p30 at 8 Mbps |
| 3 | 26 Mbps | ~14 Mbps | 1080p30 at 12 Mbps (max tested on the decoder) |

## 6. One controller at a time (rc_lock)

If two Solo-NG controllers share the camera's key, link_id and channel, both can send sticks. `rc_lock` on the camera
makes sure only one of them flies it:

- The first controller whose `RC_CHANNELS_OVERRIDE` arrives holds the sticks (the **lock**).
- **While the vehicle is armed**, sticks (`RC_CHANNELS_OVERRIDE` and `MANUAL_CONTROL`) from any other controller are
  dropped. The holder can drop out and come back (reboot, out of range) and is still the holder.
- The lock is released **only when the vehicle disarms** (`HEARTBEAT` `base_mode` bit 7, `MAV_MODE_FLAG_SAFETY_ARMED`,
  goes to 0). The next controller to send sticks takes it.
- While disarmed, a holder that has been silent for 1.5 s also gives way, so a second controller can take over on the bench.
  Until the camera has heard the first autopilot heartbeat (after a camera reboot), the vehicle is treated as armed.
- Everything else (heartbeats, mode commands, parameters, a GCS forwarded by `MAV_GCS_FWD`) passes untouched, both ways.

How a controller is recognised: every controller's packets leave the camera's `wfb_rx` from 127.0.0.1, so the IP address
cannot tell them apart. `rc_lock` uses the MAVLink sysid/compid of the overrides instead. All controllers use sysid 255
(`SYSID_MYGCS`), so each Solo-NG controller gets its own `GCS_COMPID`: the first time camera mode starts, `start-rc.sh`
replaces the old shared default 190 with a value from 200-249 derived from the Wi-Fi MAC and saves it in `openipc.conf`.
ArduPilot only checks the sysid for overrides. Two controllers can land on the same number (about 1 in 50); then set
`GCS_COMPID` by hand on one of them.

Where it sits on the camera (`/usr/bin/wifibroadcast`, `start_telemetry()`; original kept as `wifibroadcast.bak`):

```
uplink    wfb_rx -p 144 -> 127.0.0.1:14550 -> rc_lock -> 14549 -> mavfwd -> FC serial
downlink  FC serial -> mavfwd -> 14553 -> rc_lock -> 14551 -> wfb_tx -p 16
```

`rc_lock` (`build/rc_lock/rc_lock.c`, static ARMv7, ~360 KB) runs in a respawn loop and logs to syslog (`logread | grep rc_lock`).
Live state: `cat /tmp/rc_lock.status` (armed, lock holder `sysid/compid`, passed/dropped counts).

Install or update (on the bench, disarmed: it restarts the camera's radio for a few seconds), from the repo root:

```sh
make -C build/rc_lock arm test                 # rc_lock.arm + the PC bench test
scp -O build/rc_lock/rc_lock.arm scripts/camera/install-rc-lock.sh root@CAMERA:/tmp/
ssh root@CAMERA 'sh /tmp/install-rc-lock.sh /tmp/rc_lock.arm'
ssh root@CAMERA 'sh /tmp/install-rc-lock.sh --undo'    # back to plain mavfwd
```

A camera flashed again (sysupgrade) loses it; install it again.

Limit: this works at the MAVLink level. At the radio level, two controllers transmitting on the same link_id and key
still disturb each other's uplink (the camera's `wfb_rx` follows one transmitter's session at a time), so the holder's
sticks can arrive less often while a second controller is transmitting. Keep a second controller off, or on another
link_id, while flying.

## Ground side summary

1. `gs.key` is already on the controller (`/opt/solo-openipc/keys/gs.key`).
2. Fit the WLE200NX; check `iw phy phy0 info | grep 5805` shows channel 161 enabled.
3. Video starts with `start-video.sh` (or at power-on with `VEHICLE=camera`); settings mode (Preset 1 + Preset 2) brings the
   phone page back. Logs: `/log/solo-openipc/` (`start-video.log`, `wfb_rx-video.log`, `gst-video.log`, `osd.log`).
