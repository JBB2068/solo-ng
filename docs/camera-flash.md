# Flashing an Eachine Sphere Link Camera for Solo-NG

This is the repeatable procedure for flashing an Eachine Sphere Link air unit (SigmaStar `ssc30kq`, `imx335`, 16 MB NOR
flash, `RTL8812EU` USB Wi-Fi `0bda:a81a`) from stock APFPV / older OpenIPC firmware to the OpenIPC `wfbng` build used
by this project.

A helper script automates the steps below: `scripts/host/flash-camera.ps1`.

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

## 7. Automated OTA update from the setup screen (`http://10.1.1.1/`)

Once a Sphere Link camera is already running OpenIPC `wfbng` (with the controller's `controller-camera.pub` key
installed), you can update its firmware from the controller's settings page with no laptop or internet:

1. **Pre-stage the firmware onto the controller** (once, or upload any `.tgz` from a phone/laptop on the `10.1.1.1`
   page):
   ```cmd
   scripts\host\deploy-camera-fw.cmd
   ```
   This copies `openipc.ssc30kq-nor-wfbng.tgz` to `/log/solo-openipc/camera-fw/` on Artoo.
2. On `http://10.1.1.1/` under **Camera firmware (5.8 GHz OTA)**, click **Flash camera over 5.8 GHz**.
3. The controller switches to camera mode (`solo-ng-mode.sh camera`) and runs `bin/camera_flash.py`, which:
   - Waits for the camera (`10.5.0.10`) over the 5.8 GHz tunnel, verifies `ssc33x`/`ssc30kq` and `mtd4:`.
   - Uploads `uImage.ssc30kq` and `rootfs.squashfs.ssc30kq` via `dropbearmulti dbclient` and MD5-verifies both.
   - Runs `sysupgrade` **without** `-n` or `-z` (preserving `drone.key`, `wfb.yaml`, `majestic.yaml`, and SSH keys).
   - Shows live progress on the controller screen and waits for the camera to reboot back onto the link.
