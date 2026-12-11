# Project: Solo-NG: 3DR Solo Controller (Artoo) -> WFB-NG Ground Station for OpenIPC Air Units

## 1. Project Goal
Convert a 3DR Solo Controller (Artoo) into **Solo-NG**, a standalone 5.8 GHz WFB-NG ground station for OpenIPC air units that:
1. Receives 5.8 GHz WFB-NG digital video from an **Eachine Sphere Link** air unit using an internal **Compex WLE200NX** (Atheros AR9280, `ath9k`) miniPCIe card.
2. Hardware-decodes the **H.264** RTP/UDP stream on the i.MX6 VPU and outputs it to the controller's **HDMI port**.
3. Reads Artoo sticks/buttons and sends **MAVLink `RC_CHANNELS_OVERRIDE`** back to the aircraft over the WFB-NG bidirectional MAVLink link (with an optional future path for external ELRS/CRSF).

## 2. Target Hardware & Environment Constraints
- **Ground Hardware:** 3DR Solo Controller (Artoo) — Freescale i.MX6 Solo (ARMv7 Cortex-A9, 1 GHz, hardware VPU/GPU) + STM32 co-processor for sticks/buttons/screen (`/dev/ttymxc1`).
- **Ground OS:** OpenSolo / 3DR Poky (Yocto-based Linux, older kernel and glibc, Python 2.7).
- **Ground Radio:** Compex WLE200NX (2x2 MIMO, 2.4/5 GHz, Atheros AR9280, native `ath9k` driver with monitor mode and packet injection).
- **Air Unit:** Eachine Sphere Link (5.8 GHz, 800 mW, OpenIPC firmware). **Must be configured for H.264 output** because the i.MX6 VPU does not support hardware H.265 decoding.
- **Dev Host:** Ubuntu / WSL2 Linux machine with SSH access to the controller (`root@10.1.1.1`).

## 3. Architectural Decisions (Do Not Deviate Without Asking)
1. **No Python 3 / Twisted on Artoo:** Do NOT try to install `wfb-ng`'s Python/Twisted control plane (`wfb-server`) on the Solo controller. Cross-compile ONLY the C/C++ data-plane binaries (`wfb_rx`, `wfb_tx`, `wfb_keygen`) along with `libsodium` and `libpcap`, statically linked or with bundled `.so` files, and orchestrate them with simple POSIX shell scripts.
2. **Non-Destructive Deployment:** Never overwrite stock OpenSolo system binaries or configs without first creating `.bak` copies. Install all new binaries, keys, and scripts under `/opt/solo-openipc/`. Provide a clean `enable.sh` / `disable.sh` toggle to switch between stock Solo mode and Solo-NG mode.
3. **Hardware Video Decode Only:** Use the i.MX6 GStreamer hardware VPU decoder (`imxvpudec` / `vpudec` + `imxv4l2sink` / `mfw_v4lsink`, verified during Phase 1) rather than CPU decoding.

## 4. Phased Execution Plan

### Phase 1: Target Recon & Baseline Audit
- SSH into Artoo (`root@10.1.1.1`) and capture a hardware/software inventory into `docs/target-inventory.md`:
  - `uname -a`, `ldd --version`, `cat /etc/os-release`, CPU flags (`cat /proc/cpuinfo` to confirm NEON).
  - Installed GStreamer version and available i.MX6 VPU/HDMI plugins (`gst-inspect-1.0` or `gst-inspect-0.10`).
  - Current stock Wi-Fi services (`hostapd`, `wpa_supplicant`, `sololink`, `shotmanager`, `artoo` daemons) and how they bind to `wlan0` and `/dev/ttymxc1`.
  - Verify Compex WLE200NX detection (`lspci`, `iw list`, confirm 5 GHz channels and `monitor` mode).
- **Exit Gate:** `docs/target-inventory.md` is complete and we know the exact glibc version, GStreamer plugins, and 5 GHz channel list.

### Phase 2: Cross-Compile WFB-NG Data Plane (ARMv7)
- Set up a reproducible cross-compilation script (or Docker container) targeting Artoo's exact ARMv7 ABI and glibc version.
- Build `libsodium`, `libpcap`, and `wfb-ng` C/C++ binaries (`wfb_rx`, `wfb_tx`, `wfb_keygen`) with ARM NEON FEC enabled if supported.
- Deploy to `/opt/solo-openipc/bin/` and verify `--help` and `wfb_keygen` run cleanly on Artoo with zero missing shared libraries.
- **Exit Gate:** `wfb_rx` and `wfb_tx` execute cleanly on Artoo and can bind to `wlan0` in monitor mode on a 5.8 GHz channel (e.g., channel 161).

### Phase 3: 5.8 GHz Video Receive & HDMI Pipeline
- Document the required Eachine Sphere Link `majestic.yaml` / `wfb.conf` settings (H.264, matching channel, matching `gs.key`/`drone.key`, matching `link_id`).
- Build a startup script `/opt/solo-openipc/start-video.sh` that:
  1. Stops stock Solo Wi-Fi/video services cleanly.
  2. Sets `wlan0` to monitor mode on the target 5.8 GHz channel.
  3. Launches `wfb_rx` forwarding decrypted RTP video to `127.0.0.1:5600`.
  4. Launches the i.MX6 GStreamer pipeline to decode UDP `5600` H.264 and output to HDMI with minimal buffering/latency.
- **Exit Gate:** Live, low-latency 720p/1080p H.264 video from the Eachine Sphere Link displays on an HDMI monitor connected to the Solo controller.

### Phase 4: Bidirectional MAVLink & Stick RC Bridge
- Inspect how Artoo exposes stick/button telemetry (either directly from `/dev/ttymxc1` or via the existing local UDP stream).
- Write a lightweight daemon (C or Python 2.7 compatible) that:
  - Reads stick axes and switches.
  - Maps them to standard RC channels (1000–2000 µs) with trim/calibration support.
  - Emits MAVLink `RC_CHANNELS_OVERRIDE` (msg #70, `SYSID_MYGCS=255`) at 30–50 Hz to local UDP for `wfb_tx` MAVLink uplink.
- Configure `wfb_tx` (uplink, MCS 0 for maximum range) and `wfb_rx` (downlink telemetry) on the MAVLink stream ports.
- Document required ArduPilot failsafe parameters (`SYSID_MYGCS`, `RC_OVERRIDE_TIME`, `FS_GCS_ENABLE`).
- **Exit Gate:** Moving Solo sticks moves RC bars in Mission Planner / ArduPilot, and cutting the radio link triggers ArduPilot GCS failsafe within the configured timeout.

### Phase 5: Packaging, Toggle & Bench Validation
- Create `enable.sh` and `disable.sh` scripts for one-command switching between stock OpenSolo and Solo-NG modes.
- Add a lightweight status script (`status.sh`) that reports `wfb_rx` RSSI, FEC recovered/lost packets, and active processes.
- Document full bench-test checklist and antenna/power notes in `README.md`.

### Phase 6: Phone Web Settings Page (later; planning only)
- A lightweight settings/status page served by the controller on the SoloLink AP (`http://10.1.1.1:8080/`), opened from a phone on the controller's Wi-Fi.
- **Server:** stock Python 2.7 `BaseHTTPServer` (single file under `/opt/solo-openipc/web/`). BusyBox 1.21.1 on Artoo has no `httpd` applet and there is no lighttpd, so shell CGI would need a server we don't have. No Python 3, no extra packages.
- **Controls:** 5.8 GHz channel, downlink/uplink MCS and bitrate hint, FEC k/n, `link_id`, regenerate/upload/download `gs.key` (and `drone.key` for the air unit), and Solo-NG mode enable/disable (calls `enable.sh` / `disable.sh`).
- **Status:** `wfb_rx` RSSI, packets, FEC recovered/lost, decoder fps, running processes (reuses `status.sh` output).
- **Storage:** settings in one shell-sourceable file `/opt/solo-openipc/etc/openipc.conf`, read by `start-video.sh` and the Phase 4 scripts. The page writes only that file and the key files; it never edits `/etc/`.
- **Safety:** bind only to the AP interface, simple PIN or the AP's WPA2 as the trust boundary, validate every value against a whitelist, and apply changes by restarting the Solo-NG scripts (never stock services).
- Note: while the Wi-Fi card is in 5.8 GHz monitor mode for WFB-NG, the SoloLink AP is down (single card), so the page is reachable only in stock mode, or if a second interface/AP is added. Settle this before building.
- **Exit Gate:** from a phone, change the channel and MCS, see them take effect after restart, and see live RSSI/FEC numbers.

## 5. Rules for Claude Code
- **Work one phase at a time.** Do not start the next phase until the current phase's Exit Gate is verified on hardware.
- **Ask before making destructive changes** to `/etc/`, init scripts, or `/firmware/` on the Solo controller.
- **Keep scripts readable and dependency-free** (POSIX `sh`, standard C, or stock Python 2.7 only on target).
- **Maintain a running `PROGRESS.md`** tracking what works, exact commands run, and any blockers encountered.