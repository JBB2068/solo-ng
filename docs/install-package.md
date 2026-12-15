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

- **What is inside:** `installer/` (engine.py = the steps, link.py = Wi-Fi and SSH, setup_app.py = the window), the two
  packages, Solo Web Utility's own installer with its Open Solo 4 images and Cube firmware. No radio keys, no personal settings.
- **Open Solo update:** Solo Web Utility's Full Install, started without its web page (`installer/full_install.py`). It runs on
  its own on the Solo with a log in `/log/solo-ng-full-install.log`, so a Wi-Fi drop can't stop it halfway.
- **Login:** the standard factory login, taken from Solo Web Utility's installer when the exe is built. Nothing is stored on the PC,
  except the controller's Wi-Fi in Windows.
- **Build:** commit, `python scripts\host\make-package.py`, `python scripts\host\make-setup-exe.py` -> `build\out\setup\Solo-NG-Setup.exe`.
  The exe checks itself at the end (`--selftest FILE`). Test of the steps without devices: `python scripts\host\test-installer.py`.
- **Not signed:** Windows SmartScreen warns about an unknown publisher (More info, Run anyway).
- **Not tested yet:** a real update of an older Solo or controller. Try that on spare units before publishing.

## Mac and Android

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
  only if an older ground-station install had changed it. Also the HDMI boot pictures (`/usr/bin/psplash`, `/3dr.fb.gz`, backups `*.bak`) unless `-NoSplash`.
  `/etc/hostapd.conf` only if the card needs it (next point). Uninstalling restores them.
- **Swapping the Wi-Fi card:** no reinstall. `wifi-card.sh` runs at every start and compares what `/etc/hostapd.conf` asks for
  (`ht_capab`) with what the card reports. The WLE200NX has no LDPC and no SHORT-GI-20, so the stock hostapd refuses to start
  with it; the script removes that line, sets `acs_num_scans=1` and starts the Wi-Fi again (first start after the swap only).
  With the stock card back, the original lines return. Wi-Fi name, password, keys and settings never change. Backup:
  `/etc/hostapd.conf.bak-solo-ng`. If the Wi-Fi still doesn't come up, `ap-watchdog.sh` tries channel 6 after 45 s.
- **Uninstalling with the WLE200NX fitted** leaves the corrected Wi-Fi settings in place, or the controller would have no Wi-Fi.
  Put the backup back before fitting the stock card if you want its full speed; it also works without.
- **Backups:** an earlier `/opt/solo-openipc` is saved in `/log/solo-openipc-backup/` before an update or removal.
- **Controller screen:** the STM32 firmware is not flashed. Without 4.0.0-ng3 messages show in the top bar only. To flash it:
  `sh /opt/solo-openipc/flash-artoo.sh ng3`, undo `... stock`.
- Tests without a controller: `python scripts\host\test-setup-controller.py` and, in WSL,
  `sh scripts/host/test-update-opensolo.sh`.
- Test: `scripts/target/test-package.sh` installs, updates and removes the package in a throwaway folder on a controller.
- Built files that are not in git (`hdmi_osd`, `dvr_rec`, `wfb_tun`, `tun.ko`, splash, stock STM32 firmware) are expected in
  `build\out\controller\`; they were copied from the working controller on 2026-12-10.
