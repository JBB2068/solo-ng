# Solo-NG as the boot default

Since 2026-12-03 the controller can boot straight into Solo-NG mode (`install-boot-default.sh`, `BOOT_MODE=ng`).
Since 2026-12-04 it can instead boot stock and switch with A + B (`install-boot-default.sh --switch`,
`BOOT_MODE=stock`; see `solo-ng-switch.md`). Everything below can be undone with one command.

## What changed on the controller

All edits are in the rw overlay (`/mnt/rootfs.rw`); a factory reset or a clean install of Open Solo also undoes them.

| File | Change | Backup |
|---|---|---|
| `/etc/inittab` | 8 stock entries commented out with the prefix `#solo-openipc# ` (table below) | `/etc/inittab.solo-openipc.bak` |
| `/etc/rc.local` | one line before `exit 0`: `[ -x /opt/solo-openipc/boot.sh ] && /opt/solo-openipc/boot.sh \|\| true  # solo-openipc` | `/etc/rc.local.solo-openipc.bak` |
| `/opt/solo-openipc/boot.sh` | new: starts the Solo-NG scripts at boot | |
| `/opt/solo-openipc/etc/openipc.conf` | new keys `BOOT_VIDEO=0`, `IDLE_SLEEP_MIN=10` | `openipc.conf.bak-boot` |
| `/opt/solo-openipc/bin/rc_bridge.py` | idle sleep (below) | previous version in git |

Installed with `scripts\host\deploy-boot.cmd` (copies files) and `sh /opt/solo-openipc/install-boot-default.sh` (edits `/etc`).

### Stock services disabled (inittab)

| Id | Program | Why it is not needed |
|---|---|---|
| `SRVY` | `survey_log` | one-off Wi-Fi channel survey logged at boot |
| `PAIR` | `pair_server.py` | pairs with a 3DR Solo; writes `/var/run/solo.ip` (which the RC bridge owns) and switches to runlevel 4 |
| `APP` | `app_server.py` | Solo app link (runlevel 4) |
| `WIFI` | `logRCUp.sh` | logs Wi-Fi TX bytes per second (runlevel 4) |
| `STRM` | `app_streamer` | Solo video to the phone app (runlevel 4) |
| `HDMI` | `hdmiout` | Solo video to HDMI; would fight our decoder for the VPU/HDMI (runlevel 4) |
| `TLM` | `telem_ctrl` | Solo telemetry (runlevel 4) |
| `TLG` | `tlog` | Solo telemetry log (runlevel 4) |

Without `pair_server` the controller never leaves runlevel 3, so the runlevel-4 daemons could not start anyway; they are
disabled too so that nothing can bring them back by switching runlevel.

### Kept

`stm32` (screen, sticks, buttons; the RC bridge reads it), the HDMI splash (`SPSC`, Solo-NG image), `proc_top` and
`log_temp` (small logs in `/log`, useful for debugging heat and load), `sshd`, `hostapd` + `dnsmasq` (the SoloLink AP:
SSH and later the phone settings page), `checknet` (reboots if the PCIe Wi-Fi card fails to come up), and the STM32
firmware updater (`rcS S60updateArtoo.sh`, used by `flash-artoo.sh`).

## What runs at boot

`/etc/rc.local` runs at the end of runlevel 3, before init starts `stm32`. `boot.sh` logs to
`/log/solo-openipc/boot.log` and, depending on `BOOT_VIDEO` in `openipc.conf`:

| `BOOT_VIDEO` | Starts | SoloLink AP |
|---|---|---|
| `0` (default now) | `start-rc.sh --no-radio`: RC bridge + idle screen ("Solo-NG GS") | stays up |
| `1` | `start-video.sh` then `start-rc.sh` (radio uplink/telemetry) | **goes down** (single Wi-Fi card) |
| `auto` | like `1` if the card can tune `CHANNEL`, otherwise like `0` | down only with a 5 GHz card |

`BOOT_VIDEO` stays `0` until the WLE200NX is fitted and the phone settings page (Phase 6) has settled how to reach the
controller while the card is in monitor mode. To skip `boot.sh` for one boot: `touch /opt/solo-openipc/etc/no-boot`.

## Idle power-off

The idle screen fakes a disarmed vehicle, and that also stops the STM32's own 10-minute idle power-off. With the bridge now
running at every boot, `IDLE_SLEEP_MIN` (default 10) puts the idle screen to sleep after that many minutes with no real
vehicle, no button press and no stick movement (more than 50 µs on any stick). The screen then shows the stock "waiting"
screen and the STM32's normal countdown runs, so a forgotten controller switches itself off after about 20 minutes. Any
button or stick movement brings the idle screen back. A real vehicle always counts as activity. `IDLE_SLEEP_MIN=0` turns
sleep off. The A + Pause + camera combo (disable idle power-off) still works as before.

## Verified (2026-12-03, Open Solo 4.0.0, stock 2.4 GHz card)

After `reboot`: runlevel 3; `pair_server` and all runlevel-4 daemons absent; `stm32`, `hostapd`, `dnsmasq`, `sshd` running;
`/var/run/solo.ip` = `127.0.0.1`, DNAT rule in place; bridge receiving RC at 50 Hz (`rc_in` 5667, `rc_bad` 0), button link up,
`idle_screen=1`; SSH over the SoloLink AP fine. Idle sleep with `IDLE_SLEEP_MIN=1`: `idle_screen=1` at 50 s, `idle_screen=0
idle_sleep=1` at 75 s; then set back to 10.

## Undo

Back to the stock Open Solo boot (pairing with a Solo works again):

```sh
sh /opt/solo-openipc/install-boot-default.sh --undo
reboot
```

`--undo` removes the `#solo-openipc# ` prefixes and the rc.local line; the `.solo-openipc.bak` copies stay. To restore the
exact original files instead: `cp /etc/inittab.solo-openipc.bak /etc/inittab; cp /etc/rc.local.solo-openipc.bak /etc/rc.local`.
`--check` shows what is in effect. Nothing under `/opt/solo-openipc` needs to be removed.
