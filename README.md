<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/solo-ng-logo.svg">
  <img alt="Solo-NG" src="assets/brand/solo-ng-logo-dark.svg" width="360">
</picture>

**Solo-NG** turns a 3DR Solo controller (Artoo) into a standalone WFB-NG digital-video ground station
for OpenIPC air units: 5.8 GHz video decoded on the controller's i.MX6 VPU and shown on its HDMI port,
and the Solo sticks sent back to the aircraft as MAVLink `RC_CHANNELS_OVERRIDE` over the same link.

- Project plan and rules: [`CLAUDE.md`](CLAUDE.md)
- Download the installer for Windows, Mac or Android: <https://solo-ng.open-solo.com/>
- User manual: <https://solo-ng.open-solo.com/manual>
- How to contribute: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- Air unit, boot default, OSD, RC bridge, settings page: [`docs/`](docs/)

On the controller everything lives under `/opt/solo-openipc/` (the install path keeps its original name).

## Building the Mac and Android installers

Both use the Windows installer's steps (`installer/engine.py`, `installer/link.py`) and take the files they install out of the
released `Solo-NG-Setup.exe`, so all three install the same. More in [`docs/install-package.md`](docs/install-package.md).

**On GitHub:** run the `installers` workflow (Actions > installers > Run workflow). It builds both, tries each one against a
pretend controller and Solo, and leaves the results as artifacts of the run. It publishes nothing.

**By hand:** [`.github/workflows/installers.yml`](.github/workflows/installers.yml) has the exact versions of everything.

1. Files to install (Python 3.13). `deploy_to_drone.py` comes from Solo Web Utility, at the commit named in the workflow:

       pip install pyinstaller==6.22.3 paramiko==5.0.0
       python scripts/host/extract-payload.py Solo-NG-Setup.exe deploy_to_drone.py files

2. Mac, on a Mac with python.org's universal Python 3.13 and the libraries of the workflow's "Libraries for both kinds of Mac" step:

       python scripts/host/make-setup-mac.py files 0.1.3

   The app is in `build/out/setup-mac/Solo-NG-Setup-Mac.zip`. It is not signed by Apple.

3. Android, with Java 17, Gradle 8.11.1, Python 3.13 and the Android SDK. Zip the *contents* of `files` as `android/files/files.zip`, then:

       gradle -p android assembleRelease

   The APK in `android/app/build/outputs/apk/release/` is unsigned: sign it with your own key (`apksigner`). A phone
   only updates the app from an APK signed with the same key, so uninstall the released app first.

## License

GPL-3.0 (see [`LICENSE`](LICENSE)), the same as WFB-NG, whose binaries are part of the package.
Open Solo and Solo Web Utility parts inside the installer keep their own licenses.

## Logo

The green triangle is the Solo's own, as on the controller's stock "OPEN SOLO 4" boot screen (#70D800);
the wordmark "SOLO-NG" (green NG) is Roboto Bold, the font family the controller firmware already uses, converted to outlines.
`scripts/host/make-logo.py` builds the SVGs in `assets/brand/`:

| File | Use |
|---|---|
| `solo-ng-logo.svg` | white wordmark, for dark backgrounds (HDMI splash, controller screen) |
| `solo-ng-logo-dark.svg` | dark wordmark, for light backgrounds |
| `solo-ng-mark.svg` | the triangle alone (icons, the controller's idle screen) |

The HDMI splash (`make-splash.sh`) and the patched STM32 firmware for the controller's screen
(`make-artoo-splash.sh`) are rendered from these files.
