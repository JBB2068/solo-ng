# Flashing an Eachine Sphere Link Camera for Solo-NG

This is the repeatable procedure for flashing an Eachine Sphere Link air unit (SigmaStar `ssc30kq`, `imx335`, 16 MB NOR
flash, `RTL8812EU` USB Wi-Fi `0bda:a81a`) from stock APFPV / older OpenIPC firmware to the OpenIPC `wfbng` build used
by this project.

A helper script automates the steps below: `scripts/host/flash-camera.ps1`.

## The easy way: Solo-NG Setup (Windows, Mac, Android)

On Windows and Mac, tick **Camera: OpenIPC firmware** on the first page. Ticked alone, only the camera is changed: it
gets the settings of the Solo-NG that is already on the controller (which must be on and reachable).
Before anything is written it shows which camera it found (by chip and image sensor), what runs on it and which
firmware it gets, and asks. The chip comes from the U-Boot setting `soc`: `ipcinfo --chip` says `ssc33x` for both.
The phone app asks instead: with **OpenIPC only** or **Both**, it asks *Do you want to flash an OpenIPC camera?* (yes / no camera
at this time). It lists the chips it has firmware for: `ssc30kq` (Eachine Sphere Link) and `ssc338q` (RunCam WiFiLink
1 and 2, EMAX Wyvern Link, Caddx Fly, OpenIPC Thinker, Mario and URLLC AIO). With yes it:

1. downloads OpenIPC builder's `latest` generic WFB-NG build for each chip (`openipc.ssc30kq-nor-wfbng.tgz`,
   `openipc.ssc338q-nor-wfbng.tgz`) before it joins the controller's Wi-Fi, checks the `.md5sum` files inside, and
   keeps them (`%LOCALAPPDATA%\Solo-NG\camera-fw`, Mac `~/Library/Caches/Solo-NG/camera-fw`) for runs without
   internet. If that fails it can try again at the end, back on the usual network. (The board builds such as
   `ssc338q_wfbng_runcam-wifilink` are the generic build plus an upgrade URL.)
2. installs the controller as usual, then reads the controller's `drone.key`, camera channel, width, link ID and
   camera-page key (`bin/camera.py --key`), and records that link in `etc/camera-link.conf`;
3. after the controller restarts, goes back to the computer's or phone's own network (Wi-Fi or Ethernet, e.g. a
   USB Ethernet adapter on a phone) and asks the owner to plug the camera's Ethernet into the router; it finds
   the camera by scanning the private /24 networks for dropbear SSH (root with a blank password, `12345`, or a
   password the owner types) and reads its chip (`ipcinfo --chip`, `fw_printenv soc`);
4. saves every `/dev/mtdN` (MD5-checked) to `Documents\Solo-NG camera backups\<chip>-<time>\` (phone: its
   Download folder if allowed, else the app's own folder);
5. copies the kernel and rootfs to `/tmp/fw` and runs `sysupgrade -z -n --kernel=... --rootfs=...`;
6. waits for the camera to come back (it may get a new IP), then sets it up as in step 3 below: `drone.key`,
   `wfb.yaml` (channel/width/link ID from the controller, txpower 20, MCS 1, stbc/ldpc 0, `link_control none`,
   `mavfwd` on ttyS2), `majestic` (H.264 1280x720@30, 4096 kbps CBR, GOP 1 s), the controller's key, root password
   `12345` if it was blank, then restarts it.

Code: `installer/camera.py` and `CameraSteps` in `installer/engine.py`; tests in `scripts/host/test-installer.py`.

## 1. Firmware choice

Use the **non-split** NOR WFB-NG image from OpenIPC Builder:

- URL: `https://github.com/OpenIPC/builder/releases/download/latest/openipc.ssc30kq-nor-wfbng.tgz`
- Contains: `uImage.ssc30kq` and `rootfs.squashfs.ssc30kq`
- Why non-split: matches the stock 16 MB NOR 5-partition layout (`mtd0`..`mtd4`, 8192k rootfs).

## 2. Prerequisites (and offline field prep)

1. **While you have internet (once):** cache the firmware archive on the laptop:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Step prepare
   ```
   This downloads `openipc.ssc30kq-nor-wfbng.tgz` into `build/out/camera-fw/` (gitignored) and verifies it extracts.
   Once cached, `-Step flash -Offline` works in the field with no internet connection.
2. Connect the camera to steady power (bench supply, not a low battery) and to your laptop/LAN via Ethernet.
3. Find its IP (e.g. `192.168.1.10` on LAN, or `192.168.1.10` direct) and confirm SSH works (`root` / `12345`, or your existing key/password).
4. Make sure `config/keys/drone.key` exists in the repo (matching the controller's `gs.key`) and
   `config/keys/controller-camera.pub` exists (created by `scripts/host/deploy-menu.cmd`).

## 3. Step 1 — Back up the whole flash first

Never flash before taking an MD5-verified backup of `mtd0`..`mtd4` outside the repo:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Ip 192.168.1.10 -BackupName sphere-link-1 -Step backup
```

This verifies `ipcinfo --chip` reports `ssc30kq` and `/proc/mtd` has `mtd0..mtd4`, saves `mtd0.bin`..`mtd4.bin` and
`overlay.tar.gz` under `%USERPROFILE%\Documents\OpenIPC-backups\<BackupName>\`, and checks every MD5 against the camera.

## 4. Step 2 — Flash OpenIPC WFB-NG (works offline in the field)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Ip 192.168.1.10 -Step flash -Offline
```

It uses the cached `build/out/camera-fw/openipc.ssc30kq-nor-wfbng.tgz` (or downloads it if `-Offline` is omitted), extracts `uImage.ssc30kq` and
`rootfs.squashfs.ssc30kq`, uploads them to `/tmp/fw/`, runs:

```sh
sysupgrade -z -n --kernel=/tmp/fw/uImage.ssc30kq --rootfs=/tmp/fw/rootfs.squashfs.ssc30kq
```

and waits for the camera to reboot (~60–90 s).

## 5. Step 3 — First login & project configuration

Fresh OpenIPC `wfbng` firmware requires setting a root password on the very first SSH login:

```powershell
ssh root@192.168.1.10
# default password: 12345 -> set a new root password
```

Then run the configure step:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Ip 192.168.1.10 -Step configure
```

This installs:
- Your PC key (`~/.ssh/artoo_rsa.pub`) via `scripts/host/add-camera-key.ps1`
- The controller's HDMI-menu key (`config/keys/controller-camera.pub`) via `scripts/host/add-controller-key-to-camera.ps1`
- `.bak` backups of `/etc/drone.key`, `/etc/wfb.yaml`, `/etc/majestic.yaml`, and `/etc/rc.local`
- `config/keys/drone.key` -> `/etc/drone.key` (MD5-verified)
- `/etc/wfb.yaml`: channel `161`, width `20`, txpower `20` (10 dBm for bench; raise for flight), `mcs_index 1`, `stbc 0`,
  `ldpc 0` (required for the controller's AR9280), `link_id 7669206`, `link_control none` (and removes `alink_drone`
  from `/etc/rc.local`), `telemetry.router mavfwd` (or pass `-TelemetryRouter msposd` if not using FC RC), `serial ttyS2`,
  `mlink 1500`
- `/etc/majestic.yaml`: `h264` (required: i.MX6 VPU cannot decode H.265), `1280x720`, `60` fps, `3000` kbps `cbr`, `gopSize 1`
- Reboots the camera.

## 6. Next

- Set `VEHICLE=camera` on the controller (`docs/vehicle-choice.md`).
- Don't power the Sphere Link camera and the Solo air unit at the same time (same `drone.key`, `link_id`, and channel).
- For air-side settings and flight-controller wiring, see `docs/air-unit-settings.md` and `docs/camera-settings.md`.

## 7. Automated OTA update from the setup screen (`http://10.1.1.1/controller`)

Once a camera (Sphere Link, RunCam WiFiLink 2, or another with one of the two chips) is already running OpenIPC `wfbng` (with the controller's `controller-camera.pub` key
installed), you can update its firmware from the controller's settings page with no laptop or internet:

1. **Pre-stage the firmware onto the controller** (once, or upload any `.tgz` from a phone/laptop on the `10.1.1.1`
   page):
   ```cmd
   scripts\host\deploy-camera-fw.cmd
   ```
   This copies every camera firmware in `build/out/camera-fw/` to `/log/solo-openipc/camera-fw/` on Artoo. Keep the
   file names: they say which camera a file is for (`bin/camera_fw.py`).
2. On `http://10.1.1.1/controller` under **Camera firmware (5.8 GHz OTA)**, click **Flash camera over 5.8 GHz**.
3. The controller switches to camera mode (`solo-ng-mode.sh camera`) and runs `bin/camera_flash.py`, which:
   - Waits for the camera (`10.5.0.10`) over the 5.8 GHz tunnel and asks for its U-Boot `soc`, its `BUILD_PLATFORM` and
     its flash layout. A generic build gets `openipc.<chip>-nor-wfbng.tgz`, a board build its own again (the RunCam:
     `ssc338q_wfbng_runcam-wifilink-nor.tgz`). No matching file, or an unknown chip: nothing is changed.
   - Stops if the vehicle is armed, before the copy and again before writing.
   - Uploads the kernel and rootfs via `dropbearmulti dbclient` and MD5-verifies both.
   - Runs `sysupgrade -z` **without** `-n` (preserving `drone.key`, `wfb.yaml`, `majestic.yaml`, and SSH keys).
   - Shows live progress on the controller screen and waits for the camera to reboot back onto the link.
