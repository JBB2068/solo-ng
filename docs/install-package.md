# Install package for the controller

One package turns a stock 3DR Solo controller on **Open Solo 4.0.0** into one that also does WFB-NG. It still starts as a
normal Solo controller. With the stock 2.4 GHz card it is a Solo controller only; with the dual-band WLE200NX it is a
Solo controller on 2.4 GHz or a WFB-NG ground station (video, sticks, telemetry) for an OpenIPC camera on 5 GHz. The
power-on choice picks which (`vehicle-choice.md`). WFB-NG 2.4 GHz with the Solo was removed on 2026-12-13.

## For everyone: Solo-NG-Setup.exe

One Windows file (192 MB, no installation, no internet needed while it runs). Open it, click **Install**, done. It joins the
controller's Wi-Fi, finds the Solo, puts Open Solo 4.0.0 on first if something older runs, installs both halves, restarts both
and checks that they come back. The first page has tick boxes for what to install: controller for the Solo, controller for an OpenIPC camera, OpenIPC
firmware on a camera (the phone app asks this instead). After that it asks only:

| It asks | When |
|---|---|
| Wait for the Solo or not | no Solo answers and the controller does not have Open Solo 4 yet. With Open Solo 4 on it, the Solo does not have to be on |
| OK for the update | Open Solo 4 is missing (a clean install: settings and pairing are erased) |
| Cube colour | old Solo whose Cube doesn't say (ArduCopter 3.5.7) |
| Pair button, A + B | after an update: can't be done from the PC |
| Root password | only if the owner changed it |

- **What is inside:** `installer/` (engine.py = the steps, link.py = Wi-Fi and SSH, setup_app.py = the window), the controller
  package, Solo Web Utility's own installer with its Open Solo 4 images and Cube firmware. No radio keys, no personal settings.
- **Open Solo update, also straight from the box ("Preflight Update"):** Solo Web Utility's Full Install, exactly as it is (Jon,
  2026-12-17), started without its web page (`installer/full_install.py`). It runs on its own on the Solo with a log in
  `/log/solo-ng-full-install.log`, so a Wi-Fi drop can't stop it halfway. Afterwards the Solo updates its Cube and its arm lights change colour for a few
  minutes. On some Solos, mostly never updated ones, they never stop: after 10 full minutes switch the Solo off, wait 5 seconds, switch it on.
  Never earlier. Then: Pair button, and at the end the controller
  puts the newest Utility on the Solo (`drone_pkg.py install`).
- **Login:** the standard factory login, taken from Solo Web Utility's installer when the exe is built. Nothing is stored on the PC,
  except the controller's Wi-Fi in Windows.
- **Build:** commit, `python scripts\host\make-package.py`, `python scripts\host\make-setup-exe.py` (or `--files FOLDER`: the files of the last release from `extract-payload.py`, with a new `payload/controller.tar.gz`, `payload/VERSION` and `payload/MD5SUMS`) -> `build\out\setup\Solo-NG-Setup.exe`.
  The exe checks itself at the end (`--selftest FILE`). Test of the steps without devices: `python scripts\host\test-installer.py`.
- **Not signed:** Windows SmartScreen warns about an unknown publisher (More info, Run anyway).
- **Not tested yet:** a real update of an older Solo or controller. Try that on spare units before publishing.

## Mac and Android

**2.0.0 beta 3** (2026-12-28) from the Windows setup 20261228-6f1cf8a, uploaded as the private pre-release `setup-2.0.0-beta.3-build`.

The same steps (`engine.py`, `link.py`) with another window; `installer/core.py` holds what all three share. The files inside are
taken byte for byte out of the published Windows exe (`scripts/host/extract-payload.py`).

| | Mac | Android |
|---|---|---|
| File | `Solo-NG-Setup-Mac.zip` (202 MB, Apple chip and Intel) | `Solo-NG-Setup.apk` (213 MB, Android 7 or newer) |
| Window | `setup_app.py`, built by `scripts/host/make-setup-mac.py` | `android/` (Java screen, Python inside through Chaquopy) |
| Wi-Fi | macOS hides Wi-Fi names: the owner joins `SoloLink_...` the first time | the phone shows its own "Connect to device" box |
| Signing | not signed or notarized by Apple yet | on the PC with `config/keys/android/solo-ng.jks` (not in git, back it up) |

- **Build and test:** `.github/workflows/installers.yml` (push to the branch). It runs each finished app against
  `scripts/host/fake-devices.py`, a pretend controller and Solo behind real SSH servers. It publishes nothing.
- **Covered by the tests:** both devices already on Open Solo 4, on an Apple chip Mac, an Intel Mac and an Android 14 emulator.
- **Not tested:** joining the real Wi-Fi, an Open Solo update, real devices, a real phone.

## For developers: one command

**One command does it all** (PC, repo root; `SoloLink_XXXXXX` is the controller's Wi-Fi name):

    powershell -ExecutionPolicy Bypass -File scripts\host\setup-controller.ps1 -Ssid SoloLink_XXXXXX

It skips whatever is already done and can be run again after a problem. `-Check` only looks.

1. Joins the Wi-Fi and adds this PC's SSH key (asks for each device's root password).
2. Looks for a Solo on the controller's Wi-Fi. If none answers, it asks once: Solo or OpenIPC camera?
3. Installs Open Solo 4.0.0 where something older runs. With an older Solo, **Solo Web Utility's Full Install** updates the
   Solo, its Cube and the controller together: the script starts the utility's installer, opens its page, and waits until
   both are back. A controller alone, or with an up-to-date Solo, is updated by the script itself.
4. Installs the package on the controller. Nothing is installed on the Solo; a part that an older version put there is
   removed (`uninstall-air.sh`).

| | With a Solo | Controller + OpenIPC camera |
|---|---|---|
| Starts as | normal Solo controller | camera mode (5.8 GHz, `CAMERA_CHANNEL`) |
| Wi-Fi card | stock or WLE200NX | **WLE200NX needed**; with the stock card it stays in Solo mode until the card is fitted |
| Radio key, first time | OpenIPC's public default, which cameras come with: make your own pair later | the same |

Existing settings and keys are never replaced by these defaults.

| Once per PC | Command |
|---|---|
| Build the packages | `python scripts\host\make-package.py` -> `build\out\package\` |
| Open Solo for a controller alone | `python scripts\host\get-opensolo.py ZIP` with "Open Solo 4.0.0 Clean Install (Controller).zip" |
| For updating Solos | Solo Web Utility's Windows installer in `build\out\firmware\`, `Documents\SoloWebUtility2\release\dist\` or Downloads (the newest is used; or `-Utility FILE`) |

Single steps: `add-controller-key.ps1`, `install-controller.ps1` (both take `-Ssid`). Remove: on the controller
`sh /opt/solo-openipc/uninstall.sh`, on the Solo `sh /opt/solo-openipc/uninstall-air.sh`, then restart (Open Solo 4 stays).

- **The Open Solo update is a clean install:** it erases settings, logs, pairing and SSH keys, so the root passwords are
  asked again, the Wi-Fi password goes back to the standard one, and the two have to be paired again. It asks before it
  starts (type `UPDATE`). About 10 minutes per device; **nothing may lose power**, also because the controller's first start
  writes its screen firmware. The script waits for that before it goes on.
- **Black or green Cube:** they need different firmware, and the script says which one to choose on the utility's page. A green Cube
  never runs 3DR's own firmware, so with that (version 1.x in `/PIX_VERSION`) it is black. With ArduCopter (3.5.7 or later)
  it asks the Cube for its board name (`scripts/target/cube-info.py`: "CubeSolo" = black, "CubeGreen-solo" = green); 3.5
  doesn't give one, then the script asks you. The same check stops everything if the Solo is armed. On a Solo that came from 3DR's own software the Cube is updated after the first start on Open Solo, with one more
  restart; the script waits for that. A Solo that already has Open Solo 4 keeps its Cube firmware as it is.
- **After a Solo update, before flying:** check the settings, calibrate level and compass, and **check all stick directions
  with the props off** (`RC_REVERSE`).
- **Only one controller on at a time:** they all use 10.1.1.1.
- **Not in the package:** radio keys and personal settings. `install-controller.ps1` adds them from `config\keys\` and
  `config\local\openipc.conf` (both outside git). An update keeps the keys and settings on the controller, except that
  `config\local\openipc.conf` wins if it exists (`-Defaults` leaves it out).
- **Changes outside `/opt/solo-openipc`:** one line in `/etc/rc.local` (backup `rc.local.solo-openipc.bak`); `/etc/inittab`
  only on Open Solo 4.0.0 (`stm32` and `telem_ctrl` with small stacks; 4.1.0 has that itself, see `boot-default.md`). Also the HDMI boot pictures (`/usr/bin/psplash`, `/3dr.fb.gz`, backups `*.bak`) unless `-NoSplash`.
  `/etc/hostapd.conf` only if the card needs it (next point). Uninstalling restores them.
- **Solo Web Utility's own HDMI overlay** (`/log/hdmi_osd`): the package draws the overlay instead, so two never run at once. `old-overlay.sh` removes its
  start-up entry (`/etc/init.d/hdmi-osd` and the links in `rc4.d`, `rc0.d`, `rc6.d`); the program and its settings stay in `/log/hdmi_osd`. On a first install
  its look is copied into `openipc.conf` (on / off, opacity, text size, units, panel colour, message bar; not the message time, temperature unit or CPU panel).
  An existing `openipc.conf` wins. Uninstalling puts the start-up entry back. If someone installs it again on the Utility's Controller tab, both run until the next
  start, when `boot.sh` switches it off again. The Utility's overlay card then says "not installed"; the look is set on the controller's own settings page.
- **Swapping the Wi-Fi card:** no reinstall. `wifi-card.sh` runs at every start and compares what `/etc/hostapd.conf` asks for
  (`ht_capab`) with what the card reports. The WLE200NX has no LDPC and no SHORT-GI-20, so the stock hostapd refuses to start
  with it; the script removes that line, sets `acs_num_scans=1` and starts the Wi-Fi again (first start after the swap only).
  With the stock card back, the original lines return. Wi-Fi name, password, keys and settings never change. Backup:
  `/etc/hostapd.conf.bak-solo-ng`. If the Wi-Fi still doesn't come up, `ap-watchdog.sh` tries channel 6 after 45 s.
- **Uninstalling with the WLE200NX fitted** leaves the corrected Wi-Fi settings in place, or the controller would have no Wi-Fi.
  Put the backup back before fitting the stock card if you want its full speed; it also works without.
- **Backups:** an earlier `/opt/solo-openipc` is saved in `/log/solo-openipc-backup/` before an update or removal.
- **Controller screen:** since 2026-12-18 the install queues the Solo-NG screen firmware 4.0.0-ng4 (full-screen messages,
  vehicle voltage, Solo-NG boot logo, stock "waiting for Solo" screen with a small "NG v<release> <build date>", e.g. NG v2.0.0 20261219, at the bottom right; the release number is in `RELEASE`) and the stock updater flashes it at the next start, about a minute: keep the controller
  powered. On Open Solo 4.1.0 it is 4.1.0-ng1 (MAVLink2). `--no-screen-fw` keeps what it has. `uninstall.sh` takes a queued Solo-NG build out again if it was not flashed yet, and after one was flashed it queues the stock firmware of the installed Open Solo: the image's own `/firmware/artoo_4.1.0.bin` on 4.1.0, the package's stock 4.0.0 on 4.0.x. By hand: `sh /opt/solo-openipc/flash-artoo.sh ng4|stock`.
- Tests without a controller: `python scripts\host\test-setup-controller.py` and, in WSL,
  `sh scripts/host/test-update-opensolo.sh`.
- The same test on the PC, in a pretend controller: `wsl -u root sh scripts/host/test-package-pc.sh` (all but running the ARM programs and Python 2.7).
- Test: `scripts/target/test-package.sh` installs, updates and removes the package in a throwaway folder on a controller.
- Built files that are not in git (`hdmi_osd`, `dvr_rec`, `cockpit_video` and `web_front` (`make arm` in their `build/` folders), `wfb_tun`, `tun.ko`, splash, stock STM32 firmware) are expected in
  `build\out\controller\`; they were copied from the working controller on 2026-12-10. The published setup has them too: `extract-payload.py`, then unpack `payload/controller.tar.gz`.
