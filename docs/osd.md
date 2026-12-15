# HDMI flight OSD

`start-video.sh` starts an OSD over the HDMI video when `OSD=1` (`etc/openipc.conf`), and `stop-video.sh` stops it.
There are two looks, picked with `OSD_STYLE` (applies at the next video start):

- `panels` (default): `bin/hdmi_osd`, the HDMI overlay from SoloWebUtility2 (v0.7, C, static ARM binary) with
  Solo-NG additions. Source in `build/hdmi_osd/`.
- `classic`: `bin/osd.py`, the Python text OSD described further down.

The panels look also draws the on-screen settings menu (Preset 1 click, `docs/hdmi-menu.md`).

## Panels look (`bin/hdmi_osd`)

Rounded translucent panels, anchored to the screen corners, as in SoloWebUtility2 on the stock controller:

```
(o RTL      ARMED)            ( HDG 78° E )            (▪▪▪ 14 3D FIX | [■■■ ] 80%  16.2 V · 10.5 A)
                                                                 (▂▄▆ -61 dBm      FEC 1  LOST 1)

                                        -|-
                              (o STATUSTEXT, 8 s)
( ALTITUDE         ^ )                  ( -> HOME 20 m  SW )           ( GROUND SPEED       )
(  23.9 m       -2.0 )                                                 (  6.6 m/s           )
```

Previews: `python3 scripts/host/hdmi-osd-preview.py OUTDIR` in WSL (builds the native binary, renders demo values
over a sample frame the way the IPU blends it).

Same telemetry as below (MAVLink on `--udp OSD_PORT` from `rc_bridge.py`), plus heading, the home arrow and the
autopilot message bar. Solo-NG additions to SoloWebUtility2's program:

| Addition | Detail |
|---|---|
| Video link panel | `--wfb-log wfb_rx-video.log`: best antenna RSSI with signal bars (green > -70 dBm, amber > -80), FEC-recovered and lost packets/s; "NO VIDEO LINK" after 3 s without stats |
| Splash while no video | `--splash` raw RGB565 (start-video.sh unpacks `share/solo-ng.fb.gz` to `/var/run`): while the VPU decodes nothing, colour key off and the panels over the splash; key + opacity again when frames come |
| Settings from openipc.conf | `--settings etc/openipc.conf` reads the `OSD_*` keys below, re-read within a second of a change |
| Units | distance m/ft, speed m/s / km/h / mph / kn |
| `--demo` | moving sample values (previews, `test-osd.sh`) |

How it blends: fb0 stays RGB565 in colour-key mode (magenta = video). The plane's global alpha is `OSD_OPACITY`, so
the whole overlay is that see-through. The see-through part of a panel is mixed with the shade `OSD_BG` picks, as the
kernel has no per-pixel alpha. It redraws 5 times a second, only the panel areas, and caches the panel shapes; it runs
at nice 10 and halves its rate above 10 % CPU. Logs go to syslog (`hdmi_osd`).

Build: `make -C build/hdmi_osd arm` in WSL (Ubuntu `gcc-arm-linux-gnueabihf`, `fonts-inter` for the baked font,
PIL). `scripts/host/deploy-osd.cmd` builds and copies it.

## Classic look (`bin/osd.py`)

`bin/osd.py` (stock Python 2.7) draws flight data as text with boxes.

### Layout (1280x720, medium text, `OSD_MARGIN` 40 px from the edges)

```
[LOITER  (ARMED)]                                [|ll -52dBm  FEC 2  LOST 0]

                        [(Low battery)]          (STATUSTEXT, 6 s)
              [^ 23m  v1.2m/s  (~) 41km/h  ^ 180m]
[[] 64%  15.2V  12.4A]                                         [+ 14 3D]
```

`[...]` is a box behind the text (`OSD_BG`), `(...)` a solid coloured badge, and `|ll`, `^`, `[]`, `+` stand for the
signal, altitude, battery, GPS, speed, home and temperature icons. Numbers are white and their units a dimmer grey. With
small text the altitude/speed line sits on the bottom row between battery and GPS.

| Item | Source | Colours |
|---|---|---|
| Flight mode, armed | `HEARTBEAT` (ArduCopter mode names; other vehicles show the number) | ARMED red badge, DISARMED green badge |
| Video link | last `PKT` / `RX_ANT` lines of `wfb_rx-video.log`: best antenna RSSI, FEC-recovered and lost packets per second | signal icon green > -70 dBm, amber > -80, else red; "NO VIDEO LINK" red badge after 3 s without stats |
| Battery | `SYS_STATUS` remaining %, voltage, current | icon and % green > 30, amber > 15, else red |
| Altitude, climb, speed, home distance | `GLOBAL_POSITION_INT` relative alt, `VFR_HUD` climb and ground speed, distance to `HOME_POSITION` (or the position at arming) | units below |
| GPS | `GPS_RAW_INT` satellites and fix type | no fix red, 2D amber, 3D green |
| Messages | `STATUSTEXT`, shown for 6 s | critical: red badge, warning: amber badge, info: plain |
| No telemetry | nothing from the vehicle for 3 s | "NO TELEMETRY" amber badge, bottom rows hidden |
Telemetry path: `wfb_rx` (radio port 16) -> `rc_bridge.py` (127.0.0.1:14600) -> copy to `127.0.0.1:OSD_PORT` (14650) ->
`osd.py`. MAVLink v1 and v2 are both read. Only the vehicle with sysid `TARGET_SYSID` is shown.

### How it is drawn without slowing the decoder

The video goes VPU -> `mfw_v4lsink` -> the IPU foreground plane (fb1). The OSD draws on the background plane fb0 (the
splash plane, RGB565). The IPU display processor combines the two planes in hardware for every frame:

- `MXCFB_SET_GBL_ALPHA` 255 on fb0 makes fb0 opaque, and
- `MXCFB_SET_CLR_KEY` 0x000000 makes every pure-black fb0 pixel show the video instead.

So fb0 is filled with black, and the text (white or coloured, with a near-black `#080408` outline that never equals the
key) is drawn into it. The box behind the text is an ordered dither: a 4x4 Bayer pattern decides, pixel by pixel, whether it
shows the box colour or the key (video), so `OSD_BG_OPACITY` 50 % is every other pixel. On a TV that reads as a dark veil. The CPU only rewrites a text area when its content changes, using pre-rendered glyph rows (string
joins, no per-pixel work). This kernel (Open Solo 4, 3.10) rejects per-pixel alpha (`MXCFB_SET_LOC_ALPHA` returns
EINVAL in every pixel format, checked with `probe` ioctls), which is why it uses a colour key and dithered boxes
instead of real alpha.

While nothing is decoded (the `VPU_CODEC_IRQ` count in `/proc/interrupts` doesn't move for 1 s) the key is switched off
and fb0 shows the Solo-NG splash with the OSD on top (the box dither then mixes with the splash). When `osd.py` exits it removes the key, puts the
global alpha back to 0 (video over fb0, as before) and redraws the splash.

The fonts are DejaVu Sans Mono Bold 20, 26 and 34 px plus nine drawn icons, pre-rendered on the PC by
`scripts/host/make-osd-font.py` (WSL, PIL) into `bin/osd_font_s.py`, `osd_font_m.py` and `osd_font_l.py` (Artoo has no
fonts and no PIL).

`scripts/host/osd-preview.py OUTDIR` (WSL) runs the real drawing code on an in-memory framebuffer with demo values and
writes PNGs of several looks, with a sample frame showing through the colour key. Use it to check a layout change
before deploying.

### Bench results (2026-12-03, Open Solo 4.0.0, no radio)

`UDPBUF=2097152 sh /opt/solo-openipc/test-osd.sh`: the 1280x720@60 x264 clip replayed as RTP through the real decoder
pipeline, first without and then with `osd.py --demo` (values changing 5 times a second):

| | Frames rendered | OSD CPU |
|---|---|---|
| without OSD | 527 | |
| with OSD | 525 | 4.6 % |

The frame count is the same within run-to-run noise. Both numbers are below the clip's 900 frames because this test
harness runs `vpudec low-latency=true` and the RTP sender on the same CPU (see Phase 3 notes); the production pipeline in
`start-video.sh` does better. The point of the test is the with/without difference.

Verified on Jon's HDMI monitor (2026-12-03, `SHOW=90 sh /opt/solo-openipc/test-osd.sh`, demo values): text readable,
no black box or flicker behind it, video smooth. That run: 775 frames without vs 771 with the OSD, OSD 4.7% CPU.

Still to check: with real telemetry over the air.

## Settings (`etc/openipc.conf`, also on the phone settings page)

Both looks re-read `openipc.conf` while running (`osd.py` every 2 s, `hdmi_osd` within a second), so a change over SSH shows at once. From the
phone page it shows the next time video starts (the page and the video can't use the single Wi-Fi card at once).

| Key | Default | |
|---|---|---|
| `OSD` | 1 | 0 = no OSD |
| `OSD_STYLE` | panels | `panels` (bin/hdmi_osd) or `classic` (bin/osd.py); next video start |
| `OSD_UNITS` | metric | or imperial: the default for the three below |
| `OSD_DIST_UNIT` | (from `OSD_UNITS`) | `m` (m, km, m/s) or `ft` (ft, mi, ft/s): altitude, home distance, climb |
| `OSD_SPEED_UNIT` | (from `OSD_UNITS`: m/s or mph) | `ms`, `kmh`, `mph` or `kn` |
| `OSD_BATT_TYPE` | auto | Battery %. `auto`: the flight controller's percent (Solo smart battery, or `BATT_CAPACITY`), else a LiPo estimate from the voltage. `lipo` (3.30 to 4.20 V per cell) or `liion` (3.00 to 4.20 V per cell): always from the pack voltage, shown as `~NN%` |
| `OSD_BATT_CELLS` | 0 | Cells in series for the voltage estimate. 0 = from the highest voltage seen (4.35 V/cell); set it for Li-ion packs that may be connected part-charged |
| `OSD_TEXT_SIZE` | m | panels: 0.85x, 1x, 1.25x; classic: `s` 16x28, `m` 20x36, `l` 24x45 px characters |
| `OSD_BG` | dark | panel / box colour: `dark`, `grey`, `blue` or `none` (panels: text only) |
| `OSD_OPACITY` | 65 | panels: 10-100 %, the whole overlay over the video |
| `OSD_BG_OPACITY` | 50 | classic: 0-100 %, in steps of 1/16 |
| `OSD_PORT` | 14650 | where `rc_bridge.py` copies the telemetry |
| `OSD_MARGIN` | 40 | classic: px from the screen edge, for TVs that overscan |

Deploy: `scripts\host\deploy-osd.cmd` (builds `hdmi_osd`, appends any missing `OSD_*` keys to the device's `openipc.conf`).