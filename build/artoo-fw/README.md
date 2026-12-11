# Artoo STM32 firmware from source (controller screen)

The controller's screen, sticks and buttons are run by the STM32 firmware from
OpenSolo (`artoo/` at tag `OpenSolo-4.0.0`). Until now we only patched data in the
stock binary (`scripts/host/artoo-splash-patch.py`). This builds it from source, so the
firmware can do more. The first change is a **full-screen text page** that Linux can
show (boot choice, mode messages).

## Build (WSL2)

```sh
apt-get install -y gcc-arm-none-eabi libnewlib-arm-none-eabi libstdc++-arm-none-eabi-newlib python3-pil
sh build/artoo-fw/make-ng1.sh        # -> build/out/artoo_4.0.0-ng1.bin
sh build/artoo-fw/make-ng2.sh        # -> build/out/artoo_4.0.0-ng2.bin (md5 7003e616..., ng1 + voltage)
```

| file | what |
|---|---|
| `build-artoo-fw.sh` | The Tupfile's steps without tup: assets, compile, link, `objcopy`. gcc 14 warns a lot in the old mavlink headers, so `-Werror` is off and warnings go to `warnings.txt`. |
| `assetgen3.py` | Runs the Python 2 `tools/assetgen.py` under Python 3 and current Pillow, patched in memory. |
| `stockassets.py` | Today's FreeType draws the fonts slightly differently, and the image palettes come out in another order. This replaces every linked image, glyph and palette with the bytes from the stock `artoo_4.0.0.bin`, matched by decoding and comparing pixels. All 91 linked images and 10 fonts then match the stock binary byte for byte. |
| `patches/0001-host-text-page.patch` | The text page (below). `make-patch.sh` regenerates it from edited copies of the files. |
| `make-ng1.sh` | Source, stock assets, patch, then the Solo-NG branding, giving `artoo_4.0.0-ng1.bin`. |
| `patches/0002-vehicle-voltage.patch` | The vehicle battery voltage (SYS_STATUS `voltage_battery`) in the top bar, right after the satellite count, gray or red at 20 % or less. The top-bar text is centred in the space between it and the battery icon. Redrawn only when the shown 0.1 V changes. Jon, 2026-12-08. |
| `make-ng2.sh` | As `make-ng1.sh` with both patches, giving `artoo_4.0.0-ng2.bin`. |
| `sim/` | `sim.sh` compiles the firmware's own `gfx.cpp`, `ui_updater.cpp` and assets for the PC with a fake LCD and renders a page to PNG. Previews and partial-repaint checks need no hardware. `topbar.sh` does the same for the build's `ui_topbar.cpp` (`topbar.sh <build dir> out.png <sats> <mV> <batt %> "<text>"`). |

Size: about 248.7 KB of the 254 KB flash (the last 2 KB page holds the stick
calibration and is never erased). The code is about 12 KB larger than the stock build,
probably from the newer compiler and newlib.

## The text page

The `stm32` daemon on Linux forwards UDP 5019 unchanged as the `Updater` host message
(stock codes 0/1/2 are the "Updating system" / "updated" / "failed" screens). Two codes
are new:

* `0x03` + text shows the page. The first line is the title (large font); the part
  before `|` is green. Up to 8 body lines follow (Helvetica 16, about 36 characters).
  A body line starting with `{` is green, `}` orange, `~` gray. 255 bytes at most.
* `0x04` clears the page.

Rules in the firmware (`ui.cpp`, `ui_updater.cpp`):

* The page shows over the idle and pre-flight screens (splash, lockout, waiting, arming,
  gimbal, alerts). It never shows while the vehicle is armed, and it drops at once if the
  vehicle arms. It never covers a real update, pairing or shutdown screen.
* It drops 20 s after the last copy arrived, so a crashed script can't leave it up.
  Senders repeat it every second.
* When only body lines change (a countdown, say), only those lines are repainted.
* Buttons still go to Linux (TCP 5016) as usual.

On Linux, `bin/screen_page.py` sends the page and checks `/STM_VERSION` for `-ng`.
`boot_ask.py` and `mode_watch.py` use the page on this firmware and fall back to the
top-bar text on the stock firmware.

## Flashing

`scripts/host/deploy-artoo-fw.cmd` copies the binary and `flash-artoo.sh` to the
controller. Then `sh /opt/solo-openipc/flash-artoo.sh ng1` and a reboot: the stock
boot-time updater (`checkArtooAndUpdate.py`) flashes it through the STM32's ROM
bootloader. To undo, run `flash-artoo.sh solo-ng` (or `stock`) and reboot.
