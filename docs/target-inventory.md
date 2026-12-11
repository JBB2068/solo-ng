# Artoo target inventory (Phase 1)

Captured 2026-12-02 over SSH (`root@10.1.1.1`), read-only. Raw dumps: [`recon/artoo-recon.txt`](../recon/artoo-recon.txt), [`recon/artoo-recon-2.txt`](../recon/artoo-recon-2.txt). Scripts: [`scripts/host/recon-artoo.sh`](../scripts/host/recon-artoo.sh), [`scripts/host/recon-artoo-2.sh`](../scripts/host/recon-artoo-2.sh).

The controller clock is not set, so on-device timestamps are meaningless.

> **Updated 2026-12-02: the controller now runs Open Solo 4.0.0** (was stock 3DR SoloLink 0.6.12). The raw dumps above
> were re-captured on Open Solo 4; the 0.6.12 dumps are kept as `recon/*-sololink-0.6.12.txt`. Everything that matters
> for this project is unchanged: EGLIBC 2.18 armhf, kernel 3.10.17-rt12 (`+g4176d57`, built 2020-01-26), GStreamer 0.10.36
> with `vpudec` + `mfw_v4lsink` + `rtph264depay` (still no `h264parse`), Python 2.7.3, BusyBox 1.21.1, same AR93xx
> 2.4 GHz-only stock card (regdomain now reported as `DFS-FCC`). Differences are listed under "OS / firmware".

## Exit-gate summary

| Gate item | Result |
|---|---|
| glibc version | **EGLIBC 2.18**, hard-float ABI (`/lib/ld-linux-armhf.so.3`) |
| GStreamer + i.MX6 plugins | **GStreamer 0.10.36** only (no 1.x). Freescale `gst-fsl-plugins` 3.0.11: `vpudec`, `mfw_v4lsink`, `mfw_isink`, `mfw_ipucsc`. `rtph264depay` + `udpsrc` present; **no `h264parse`** |
| 5 GHz channel list | **Not available yet.** The stock card exposes **2.4 GHz only** (no Band 2 in `iw list`). Needs the WLE200NX, which is on order |
| Monitor mode | Supported by the stock card (`ath9k`, `monitor` in supported modes) |

## OS / firmware

| Item | Value |
|---|---|
| Kernel | `Linux 3dr_controller 3.10.17-rt12-1.0.0_ga+g4176d57 #2 SMP PREEMPT` (2020-01-26) armv7l. On 0.6.12 it was `+gee7817c` |
| Distro | 3DR Poky (Yocto) 1.5.1 |
| OS version | **Open Solo 4.0.0** (`3dr-controller-imx6solo-3dr-artoo-20200126184429`), installed 2026-12-02 as a clean install (overlay and `/log` reset). Previously stock 3DR SoloLink 0.6.12 |
| STM32 (Artoo MCU) fw | **Open Solo 4.0.0** (`/STM_VERSION` = `OpenSolo-4.0.0`, `/firmware/loaded/artoo_4.0.0.bin`). Was 0.6.14. The "Preflight Update" lockout is gone; it now shows "Waiting for Solo" |
| Boot partitions | p1 GOLDEN still holds 0.6.12 (button factory reset returns to it); p2 LATEST holds Open Solo 4 and is what boots |
| Wi-Fi / SSH after update | SSID stayed `SoloLink_XXXXXX`; new SSH host key `SHA256:...`; root password unchanged |
| libc | EGLIBC 2.18 (`/lib/libc-2.18.so`); `ldd` is not installed |
| Python | 2.7.3 (no Python 3) |
| BusyBox | 1.21.1. Its `sed` has no `-E` (use `-r`) |
| Toolchain on target | none (no gcc/make); no `opkg`; `rpm` binary exists but no package DB output |
| Useful tools present | `iw`, `iwconfig`, `iwlist`, `hostapd`, `wpa_supplicant`, `lspci`, `lsusb`, `nc`, `python` with `pymavlink` |
| Missing | `tcpdump`, `ethtool`, `socat`, `strace`, `gdb` |

## CPU / memory / storage

- CPU: ARMv7 Cortex-A9 rev 10 (`0xc09`), ~1 GHz (BogoMIPS 1988). Features: `vfp vfpv3 neon tls`. Kernel `CONFIG_NEON=y`. **NEON is available**, so wfb-ng can be built with NEON FEC.
- `/proc/cpuinfo` says "i.MX6 Quad/DualLite (Device Tree)"; the kernel runs single-core (`nosmp`). The VPU firmware is `vpu_fw_imx6d.bin`.
- RAM: 498 MB total, ~380 MB free at idle. No swap.

| Mount | Device | Size / free | Notes |
|---|---|---|---|
| `/mnt/boot` | mmcblk0p1 vfat **ro** | 87.8M, **2.3M free (97%)** | holds the rootfs squashfs. Don't write here |
| `/mnt/rootfs.ro` | squashfs loop | read-only base image | |
| `/mnt/rootfs.rw` | mmcblk0p3 ext3 | 92M, 80M free | aufs upper layer |
| `/` | **aufs** (ro squashfs + rw ext3) | 80M free | Writes land in the overlay, so the stock image underneath stays intact |
| `/log` | mmcblk0p4 ext4 | **6.9G, 6.5G free** | big persistent space |
| `/media/mmcblk0p2` | vfat | 96M empty | |
| `/run`, `/var/volatile` | tmpfs | 249M | |

Implications: `/opt/solo-openipc/` on the aufs root has about 80 MB, which is plenty for static wfb-ng binaries. Large items (recordings, logs) should go under `/log`. `/opt` does not exist yet.

## Wi-Fi hardware (stock card, stand-in until the WLE200NX arrives)

| Item | Value |
|---|---|
| PCI | `01:00.0` **168c:0030** "Atheros AR9300 Wireless LAN" (AR93xx family, rev 01), subsystem 168c:3114 |
| Driver | `ath9k` (+ `ath9k_hw`, `ath9k_common`, `ath`, `mac80211`, `cfg80211`, all as modules). Kernel log: "Atheros AR9300 Rev:3" |
| Antennas | TX 0x3 / RX 0x3 (2x2), HT MCS 0-15, HT20/HT40, LDPC RX, TX STBC |
| Bands | **Band 1 (2.4 GHz) only**: ch 1-11 at 27 dBm, ch 12-14 disabled. No 5 GHz band is exposed |
| Modes | IBSS, managed, AP, AP/VLAN, WDS, **monitor**, P2P |
| Regulatory | EEPROM regdomain 0x0 maps to **US** (`country US: DFS-UNSET`). The regdb allows 5735-5835 MHz at 30 dBm, which covers ch 149-165, once a 5 GHz card is present |
| Interfaces | `wlan0` (managed, down, xx:xx:xx:xx:xx:xx) and `wlan0-ap` (AP `SoloLink_XXXXXX`, ch 4 / 2427 MHz, 10.1.1.1/24). Both are on `phy0` |
| Distance | `iw phy0 set distance 1800` in `/etc/network/interfaces` |

**What this means:** the stock card uses the same `ath9k` driver stack the WLE200NX needs, so the kernel side (cfg80211/mac80211/ath9k, `CONFIG_PACKET=y`) is already in place. But the card is 2.4 GHz only, so it **cannot receive the Sphere Link on 5.8 GHz**. As a stand-in it can validate `wfb_rx`/`wfb_tx` binaries, monitor mode and injection on a 2.4 GHz channel, for example against a second wfb-ng node. The real 5 GHz channel list has to wait for the WLE200NX. Also, the PCIe bus shows a single root port with one device behind it, so the WLE200NX almost certainly **replaces** the stock card rather than sitting beside it (to confirm when the board is opened). Stock Solo Wi-Fi mode would then run on the WLE200NX too, since it's also ath9k and dual-band.

Kernel notes: `CONFIG_TUN` is **not set** (wfb-ng's tunnel mode won't work, but UDP mode is fine). `CONFIG_ATH9K_DEBUGFS=y` (useful for RSSI/stats). `/proc/config.gz` is available.

## Video path (HDMI / VPU)

- Kernel cmdline: `video=mxcfb0:dev=hdmi,1280x720M@60`. `fb0` = HDMI ("DISP3 BG"). The modes list includes 1080p24/25/30/50/60.
- Devices: `/dev/mxc_vpu`, `/dev/mxc_ipu`, `/dev/mxc_hdmi`, `/dev/fb0`, `/dev/fb1`, V4L2 output `/dev/video16`, `/dev/video17` (`mxc_v4l2_output`).
- VPU initialized in kernel log; firmware `/lib/firmware/vpu/vpu_fw_imx6d.bin`; libs `libvpu.so.4`, `libfslvpuwrap.so.3`, `libipu.so.0`.
- **GStreamer 0.10.36** (`gst-launch-0.10`). Relevant elements:
  - `udpsrc` and `rtph264depay` (gst-plugins-good 0.10.31)
  - `vpudec` (VPU decoder, accepts `video/x-h264`, rank 257). This is the hardware decoder to use (not `imxvpudec`, which is the 1.x name)
  - `mfw_v4lsink` (V4L2 sink, NV12/I420) and `mfw_isink` (IPU sink). Use these for HDMI output (not `imxv4l2sink`)
  - also `mfw_h264decoder`, `mfw_ipucsc`, `gstrtpjitterbuffer`
  - **no `h264parse`**. Pipelines go `rtph264depay ! vpudec` directly.
- `gst-inspect` prints `MAX resolution 1280x720` at plugin load (Freescale plugin banner). **720p is the safe first target.** 1080p decode needs to be confirmed in Phase 3.
- Stock video is the closed `sn_*` stack (`sn_master_rec`, `sn_decoder ... -j 5600`), run from `/usr/bin/video_recv.sh` by inittab entry `VID` in **runlevel 4 only**. It uses UDP **5600** locally, the same port the plan uses for wfb video, so it must be stopped in Solo-NG mode.

Candidate pipeline for Phase 3 (not run yet):
```
gst-launch-0.10 udpsrc port=5600 caps="application/x-rtp,media=video,clock-rate=90000,encoding-name=H264,payload=96" ! rtph264depay ! vpudec low-latency=true ! mfw_v4lsink sync=false
```
(`vpudec` property names still need checking with `gst-inspect-0.10 vpudec`.)

## Services and boot

`init` is SysV with BusyBox; runlevel 3 at idle ("STANDBY, not paired"). Runlevel 4 is "READY/FLIGHT".

`/etc/inittab` (key entries):

| ID | Runlevels | Command | Role |
|---|---|---|---|
| SPSC | 3 | `zcat /3dr.fb.gz > /dev/fb0` | splash to HDMI |
| SRVY | 3 | `survey_log` | Wi-Fi channel survey into `/log/3dr-solo.log` |
| **RCTX** | 345 | `stm32` (respawn) | **owns `/dev/ttymxc1`** (STM32 link at 115200), sticks/buttons/screen |
| PAIR | 345 | `pair_server.py` (respawn) | pairing |
| VID | 4 | `video_recv.sh` | stock video receive |
| TLM | 4 | `telem_ctrl.py` | telemetry |
| TLG | 4 | `tlog` | telemetry log |
| mxc | all | `/etc/init.d/rc_mxc.S` | getty on `ttymxc0` console |

rc3.d/rc4.d/rc5.d start: dbus, sshd, apmd, dnsmasq, **hostapd**, hwclock, syslog, avahi, ofono, neard, rc.local.
Network: `/etc/init.d/netinit` creates `wlan0-ap` (`iw phy phy0 interface add wlan0-ap type __ap`). `hostapd` runs on `wlan0-ap` (`/etc/hostapd.conf`, `hw_mode=g`, ACS over channels 4-11, WPA2). `dnsmasq` serves DHCP/DNS. NAT masquerade is enabled. `wlan0` is configured for `wpa_supplicant` (wext) but is down (`StationEnable=False`).

Processes at idle: `stm32`, `pair_server.py`, `hostapd`, `dnsmasq`, `sshd`, `avahi`, `ofonod`, `dbus`, `rpcbind`, `syslogd/klogd`, `udevd`. CPU is about 90% idle.

Open ports: TCP 22, 53, 111, 5016 (button events). UDP 53, 67, 111, 5005 (RC), 5501 (pairing), 5012-5019 (localhost, stm32/pair/mav IPC), 5353 (mDNS).

## Sticks / buttons (input for Phase 4)

From `/etc/sololink.conf` and `/usr/bin/*.py`:
- `stm32Dev=/dev/ttymxc1 @115200` is held exclusively by the `stm32` daemon (fd 17). Host protocol packet IDs (`stm32_defs.py`): NOP 0, **DSM 1** (RC channels), CAL 2, SYSINFO 3, MAVLINK 4, RAW_IO 5/6, PAIR 7-9, SHUTDOWN 10.
- `stm32` publishes RC frames as a **26-byte packet**: `<u64 timestamp_us><u16 seq><8 x u16 channels>`, little-endian (`rc_pkt.py`). It sends them to Solo on **UDP 5005** (`rcDestPort`) and to POSIX shared memory **`/rc_shm`** with semaphore **`/rc_sem`** (`rc_ipc.py`).
- PWM range: in 1000-2000, throttle out 1000-1900. Stick mapping config: `/firmware/cfg/stick-cfg-*.cfg`. Calibration tools: `stick-cal.py`, `stick-axis-cfg.py`.
- Button events come from TCP **5016** as 12-byte messages `<u64 ts><u8 id><u8 event><u16 mask>` (`btn_msg.py`). IDs: Power 0, Fly 1, RTL 2, Loiter 3, A 4, B 5, Preset1 6, Preset2 7, CameraClick 8.
- So a Phase 4 bridge can probably **reuse the stock `stm32` daemon**. It can read `/rc_shm` or listen for the 26-byte UDP RC packets instead of talking to `/dev/ttymxc1` directly. That keeps the screen and buttons working. To be confirmed in Phase 4.

## Access / misc

- SSH: OpenSSH 6.2. ECDSA host key `SHA256:...`. A dedicated RSA key (`~/.ssh/artoo_rsa`) is installed in `/home/root/.ssh/authorized_keys`; ed25519 is not supported by this sshd. Use `ssh -F scripts/host/ssh_config artoo` from the repo root.
- Pairing record: `/log/3dr-pairing.conf` lists Solo `xx:xx:xx:xx:xx:xx`.
- Wi-Fi passphrases were redacted in the recon output.

## Open items

1. 5 GHz channel list, monitor mode and injection on 5.8 GHz: **blocked until the WLE200NX is installed**. Then re-run `scripts/host/run-recon.cmd`.
2. Confirm `vpudec` properties and whether 1080p decode works (Phase 3).
3. Decide whether Solo-NG mode stays in runlevel 3 (no stock video/telemetry) or uses a custom runlevel.
