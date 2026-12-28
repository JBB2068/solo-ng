# Drone package: the website's part on the Solo

The website is on the controller (`site-server.md`). Firmware updates, the Solo's logs, its Wi-Fi settings and pairing run on the Solo, in a
small program (`solo_web_app.py`, 36 files, 239 KB). The controller package carries it and puts it on the paired Solo:
settings page (`http://10.1.1.1/controller`), section "Solo Web Utility on the Solo": Install / Update, Remove.

| Where | What |
|---|---|
| `scripts/host/make-drone-package.py REPO [COMMIT]` | packs a SoloWebUtility commit into `build/out/controller/share/solo-drone.*`; run it before `make-package.py` |
| `package/drone/` | `install.sh`, `uninstall.sh`, `common.sh`: run on the Solo |
| `bin/drone_pkg.py` (controller) | `status`, `install`, `remove`; used by `/api/drone` in `settings_server.py` |

**Install:** Open Solo 4.0.0 or later, normal Solo mode, heartbeats heard and all disarmed (checked again after the copy), no
update or calibration running (`/api/busy`). The package goes over the controller's Wi-Fi and is checked with MD5. The
installer then runs on the Solo by itself, so a dropped link can't stop it. The new version is put together next to the
old one and swapped in. If its page does not answer within 90 s, the old one goes back.

**Kept:** `auth.json`, `solo_sessions.json`, `solo.param`, `extSettings.local.conf`, `backups/`, `/log/firmware`.
**On the Solo afterwards:** `/log/SoloWebUtility2`, the two newest earlier versions in `/log/solo-drone-backup`,
`/etc/inittab.solo-drone.bak` (only if inittab was changed), `/log/solo-drone-install.log`.
**Open Solo updates** delete the changed `/etc/inittab` on the Solo, and with it the line that starts the program (seen on
2026-12-21 with 4.1.0: 10.1.1.10 refused, 10.1.1.1 said "Link Lost" and had no Cube version). One line in `/etc/rc.local` runs
`keep-start.sh` at every start, which puts it back. A normal update leaves `rc.local` alone: `sololink_config --update-apply`
on the Solo deletes only `/etc/inittab` and `*VERSION*` from the settings partition (read there 2026-12-22, not yet seen in a real
update). A clean install or a reset empties that partition: then Update on the settings page puts both lines back.
**Firmware files:** the package carries the current `Solo.param`, `SoloGreen.param` and both 4.7.3 Cube files. At its start the
program replaces older shipped copies in `/log/firmware` with them; old `.param` files stay as `.old`, own builds are kept.
**Remove** moves the program to `/log/solo-drone-backup/removed` and takes out its inittab line.

A Solo with 3DR's own software gets Open Solo first: `new-solo.md`.

Not handled: a Solo with a changed root password (the page says so), and power lost in the moment between the two
renames: then the program is in `/log/solo-drone-backup` and another Install puts a new one in place, with the factory
password. The Solo's own old HDMI menu (`osd_menu.py`) is still in it and gives way to the controller's.

Test (PC, cut off from every network): `scripts/host/test-drone-package.py`. It uses Python 3 and the PC's shell tools;
on the real devices only these were checked, without changing anything: all files compile on Python 2.7.3, and the
Solo's BusyBox has the commands used.