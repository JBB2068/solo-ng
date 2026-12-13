# Solo-NG at boot

The controller always boots as a normal 3DR Solo controller (pairing, stock app, HDMI). `install-boot-default.sh` adds one
line to `/etc/rc.local` that runs `/opt/solo-openipc/boot.sh`, which starts the settings server, the A + B watcher and,
depending on `VEHICLE` (`vehicle-choice.md`), the OpenIPC camera mode or the power-on question.

The older dedicated ground-station boot (`BOOT_MODE=ng`, `BOOT_VIDEO`: stock pairing and runlevel-4 daemons commented
out of `/etc/inittab`) was deleted on 2026-12-13. Installing again re-enables any entries an older install commented out
and drops `BOOT_MODE` / `BOOT_VIDEO` from `openipc.conf`; `--switch` is still accepted as the old name of a plain install.

## What changes on the controller

All edits are in the rw overlay (`/mnt/rootfs.rw`); a factory reset or a clean install of Open Solo also undoes them.

| File | Change | Backup |
|---|---|---|
| `/etc/rc.local` | one line before `exit 0`: `[ -x /opt/solo-openipc/boot.sh ] && /opt/solo-openipc/boot.sh \|\| true  # solo-openipc` | `/etc/rc.local.solo-openipc.bak` |
| `/etc/inittab` | only re-enables entries an older install commented out (prefix `#solo-openipc# `) | `/etc/inittab.solo-openipc.bak` |

`boot.sh` logs to `/log/solo-openipc/boot.log`. To skip it for one boot: `touch /opt/solo-openipc/etc/no-boot`.

## Idle power-off

The idle screen fakes a disarmed vehicle, and that also stops the STM32's own 10-minute idle power-off. `IDLE_SLEEP_MIN` (default 10) puts the idle screen to sleep after that many minutes with no real
vehicle, no button press and no stick movement (more than 50 µs on any stick). The screen then shows the stock "waiting"
screen and the STM32's normal countdown runs, so a forgotten controller switches itself off after about 20 minutes. Any
button or stick movement brings the idle screen back. A real vehicle always counts as activity. `IDLE_SLEEP_MIN=0` turns
sleep off. The A + Pause + camera combo (disable idle power-off) still works as before.

## Undo

```sh
sh /opt/solo-openipc/install-boot-default.sh --undo
reboot
```

`--undo` removes the rc.local line (and any old `#solo-openipc# ` prefixes); the `.solo-openipc.bak` copies stay.
`--check` shows what is in effect.
