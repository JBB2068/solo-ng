# OpenIPC camera settings from the HDMI menu

Status: **built, not yet tested over the air.** It needs the 5.8 GHz WLE200NX in the controller, because the camera
only talks over the WFB-NG link. The parts that can be checked without it (whitelist, menu page, the shell sent to
the camera) are checked on the PC.

With `VEHICLE=camera` (`vehicle-choice.md`) the HDMI menu (`hdmi-menu.md`) has **Camera (air side)** where the Solo
has its Solo page. It reads the camera's settings when the menu opens and when the page opens, and **Save to camera**
writes the changed ones.

| Row | Camera setting | Values | Applies |
|---|---|---|---|
| Resolution | `video0.size` | 1280x720, 1280x960, 1440x1080, 1920x1080 | video reload (about 1 s) |
| Frame rate | `video0.fps` | 30, 60 | video reload |
| Video bitrate | `video0.bitrate` | 2 to 12 Mbps | video reload |
| Keyframe interval | `video0.gopSize` | 0.5, 1, 2 s | video reload |
| Bitrate mode | `video0.rcMode` | CBR, VBR | video reload |
| Codec | `video0.codec` | H.264 only (the i.MX6 can't decode H.265) | video reload |
| Mirror / Flip | `image.mirror`, `image.flip` | off / on | video reload |
| TX power | `wfb.yaml wireless.txpower` | 5 to 29 dBm (RTL8812EU: value x 50 mBm) | radio restart (video drops a few s) |
| Radio rate (MCS) | `wfb.yaml broadcast.mcs_index` | MCS 0 to 3 | radio restart |
| Channel / width | `wireless.channel`, `wireless.width` | shown only | — |
| Camera CPU | `ipcinfo --temp` | shown only | — |

Sizes and rates the controller can't decode are refused before anything is sent: width x height x fps must stay
within 1080p30 (so 720p60 is fine, 1080p60 and 960p60 are not). Change the frame rate first, then the size.

The channel, link ID and keys are not on the page. Both ends must change together, and a mistake would cut the link
the page depends on.

Other settings: the bitrate and MCS ladder is in `air-unit-settings.md` section 5.

## How it works

- Camera mode starts OpenIPC's IP tunnel (controller `10.5.0.1`, camera `10.5.0.10`, `vehicle-choice.md`).
- `bin/camera.py` logs in to `root@10.5.0.10` with `bin/dropbearmulti dbclient` (dropbear 2025.88, static, built by
  `build/build-dropbear.sh`) and the controller's own key `keys/camera_ed25519`. It sends a short shell script on stdin,
  so nothing is installed on the camera: `cli -g/-s` for majestic (then `killall -1 majestic`) and
  `wifibroadcast cli -g/-s` for `/etc/wfb.yaml` (then `wifibroadcast start`, two seconds after the session has closed).
- Every value is checked against the whitelist in `camera.py` before it leaves the controller.
- The menu runs each read or write in a thread, so it keeps drawing. A timeout of 15 s says "camera not answering".
- Host keys aren't checked (`dbclient -yy`). Only the holders of our WFB-NG key pair can be on the tunnel, and a
  reflashed camera would otherwise lock the page out.
- The phone page has no camera section: it only works in settings mode, and settings mode stops the radio link.

By hand on the controller (camera mode): `python /opt/solo-openipc/bin/camera.py --get` or
`python /opt/solo-openipc/bin/camera.py --set video0.bitrate=6144`.

## Install

0. If the camera is not yet running OpenIPC `wfbng`, flash and configure it with `scripts/host/flash-camera.ps1` (`docs/camera-flash.md`).
1. Build the SSH client once: `wsl sh build/build-dropbear.sh` (writes `build/out/bin/dropbearmulti`).
2. PC on SoloLink, repo root: `scripts\host\deploy-menu.cmd`. It installs `camera.py` and `dropbearmulti` with the
   menu, makes the controller's camera key once and saves its public half in `config\keys\controller-camera.pub`.
3. PC on the camera's LAN (the Sphere Link at `192.168.1.10`):
   `powershell -ExecutionPolicy Bypass -File scripts\host\add-controller-key-to-camera.ps1 192.168.1.10`.
   It adds the key to the camera's `/root/.ssh/authorized_keys` and `/etc/dropbear/authorized_keys`.
4. Camera mode, menu open, **Camera (air side)**: the rows should fill in. Logs: `menu.log` (`camera: ...` lines).
