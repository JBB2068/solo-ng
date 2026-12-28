# A new Solo, straight from the box

Jon, 2026-12-17: "I meant a Solo and controller that are brand new in the box. It requires Preflight Update to fly. This
program needs to accomplish that by installing Open Solo 4 on both the controller and Solo."

**Both new: the setup program** (`installer/`). A controller from the box has none of our software, so a computer or phone has to
start it. It uses Solo Web Utility's own Full Install, not the script below (Jon: "The installer should use the exact process that
the Solo Web Utility uses"): `install-package.md`. A version with its own process was built and dropped the same day (5003f29).

What is known about units from the box: Jon's controller came with 0.6.12 (April 2015; its factory copy is in
`backup/artoo-sololink-0.6.12`). It showed "Preflight Update", and the same controller update worked on it on 2026-12-02. With
different versions 0.6 connects the Wi-Fi but stays in runlevel 3 (no telemetry, no sticks); SSH works there. For the Solo only 3DR's
2.4.2 was at hand; the factory copy in Jon's Solo has been replaced by Open Solo.

**Only the Solo is new: the controller's page**, the rest of this file.

# From the controller

Jon, 2026-12-17: "I need this software to be able to update a new Solo by installing our Solo Web Utility version of
Open Solo 4". **Built and tested on the PC only. Not yet tried on a real Solo.**

Settings page (`http://10.1.1.1/controller`), section "Solo Web Utility on the Solo". When the paired Solo does not have
Open Solo 4.0.0, it offers **Put Open Solo 4 on this Solo**. The controller needs Open Solo 4.0.0 and the package built with
`--solo-os`. It is not changed itself, so its settings and programs stay.

1. Pair the new Solo as usual (Pair button, 5 s, confirm on the controller). Versions may differ: both pairing programs still
   connect and go to the flight runlevel. The controller's own screen asks for an update.
2. `drone_pkg.py opensolo CUBE` checks: disarmed (heartbeats), battery at least 40 % if the Solo tells it, room in `/log`.
3. It copies the image, the Cube's firmware and `update.sh` to `/log/solo-os` on the Solo, each checked by MD5.
4. `package/solo-os/update.sh` runs on the Solo: checks storage layout and files, parks the Cube's firmware for the Utility
   (`/log/firmware/pending_cube`), puts the image and the flag `UPDATE` into `/log/updates`, empties the settings layer
   except the pairing, restarts.
5. The updater in 3DR's kernel checks the MD5, writes the system partition `mmcblk0p2` and restarts. It leaves the factory
   system `mmcblk0p1` alone, so 3DR's factory reset still works. `/log` stays.
6. Open Solo starts and connects by itself. The Utility in the image restarts the Solo once more, and Open Solo loads the
   Cube's firmware at boot (arm lights change colour). Still changing after 10 full minutes: switch the Solo off and on once.
7. The controller installs the newest Utility (`drone-package.md`). Then: calibrate.

| Goes wrong | What happens |
|---|---|
| Refused, or the copy breaks off | nothing changed on the Solo |
| Image damaged on the Solo | 3DR's updater refuses it, the old system starts again, the page says so |
| Solo not back after 15 min | the page says what to do: wait, switch off and on, pair again |
| Power lost while the system is written | expected: the factory system starts, sees `UPDATE` and does it again (read from the code, not tried) |
| The Cube does not take its firmware | the Utility is installed all the same; the page says to use Cube Only |

**Files:** `scripts/host/make-solo-os.py IMAGE FIRMWARE_FOLDER`, then `make-package.py --solo-os`. IMAGE is the Utility's
`3dr-solo.tar.gz`; its boot files must be Open Solo 4.0.0's.

**Tests:** `scripts/host/test-solo-os.py`: 8 tests with 3DR's real 2.4.2 files and the update part of the start script out of
its kernel. Also checked: `update.sh` on the controller's BusyBox in a throwaway folder; the new system's `configinit` keeps
the pairing; 2.4.2 has the same `pair_solo.py`, sshd version and root password as 4.0.0.

**Not known:** Solos that came from the factory with something older than 2.4.2. The script checks the storage layout, not the
version number. A controller that still has 3DR's own software needs Open Solo first (`setup-controller.ps1`).