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
| `/etc/inittab` | on Open Solo 4.0.0 only: `stm32` and `telem_ctrl` start with 512 KB thread stacks (they use far less memory). The `HDMI` line is never changed. Re-enables entries an older install commented out (prefix `#solo-openipc# `) | `/etc/inittab.solo-openipc.bak` |

`boot.sh` logs to `/log/solo-openipc/boot.log`. To skip it for one boot: `touch /opt/solo-openipc/etc/no-boot`.

## After an Open Solo update

`sololink_config --update-apply` deletes `/etc/inittab` from the settings partition, and with it these lines. `boot.sh`
calls `install-boot-default.sh --repair` at every start. Usually it finds nothing to do and does not even open the file for
writing. Only when a line is exactly Open Solo 4.0.0's stock one again does it replace it, and only with exactly this (the
rest of the file stays byte for byte):

```
-RCTX:345:respawn:stm32
+RCTX:345:respawn:/bin/sh -c 'ulimit -s 512; exec stm32'
-TLM:4:respawn:telem_ctrl
+TLM:4:respawn:/bin/sh -c 'ulimit -s 512; exec telem_ctrl'
```

Then it tells init to read the file, so the programs start right in that same boot, and `boot.log` says `inittab: memory
settings of RCTX TLM were gone (...): put back`. A line changed by hand or commented out is left alone.

Open Solo 4.1.0 (the build of 2026-12-21) has both lines itself, and `HDMI:4:respawn:/bin/sh -c 'export MALLOC_ARENA_MAX=1;
exec hdmiout'`. Then the install, `--repair` and `--undo` write nothing to `/etc/inittab`, and `--check` says "built into this
Open Solo" for all three. Solo-NG never adds or changes an `HDMI` line (an older Solo-NG added one on 4.0.0; `--undo` takes
that back to `HDMI:4:respawn:hdmiout`). Note: if `/etc/rc.local` is reset as well, `boot.sh` does not run and nothing is put
back; installing the package again puts the line back.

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

`--undo` removes the rc.local line (and any old `#solo-openipc# ` prefixes) and turns each of our inittab lines back into exactly the 4.0.0 line it replaced, unless the installed Open Solo has our line itself. So `/etc/inittab` is the same byte for byte as before the install (tested on 4.0.0 and 4.1.0 files). The `.solo-openipc.bak` copies stay.
`--check` shows what is in effect.
