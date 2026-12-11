<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/solo-ng-logo.svg">
  <img alt="Solo-NG" src="assets/brand/solo-ng-logo-dark.svg" width="360">
</picture>

**Solo-NG** turns a 3DR Solo controller (Artoo) into a standalone WFB-NG digital-video ground station
for OpenIPC air units: 5.8 GHz video decoded on the controller's i.MX6 VPU and shown on its HDMI port,
and the Solo sticks sent back to the aircraft as MAVLink `RC_CHANNELS_OVERRIDE` over the same link.

- Project plan and rules: [`CLAUDE.md`](CLAUDE.md)
- Download the Windows installer: <https://solo-ng.open-solo.com/>
- How to contribute: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- Air unit, boot default, OSD, RC bridge, settings page: [`docs/`](docs/)

On the controller everything lives under `/opt/solo-openipc/` (the install path keeps its original name).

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
