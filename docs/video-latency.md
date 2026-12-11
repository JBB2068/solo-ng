# Video latency: stock SoloLink vs Solo-NG (2026-12-04)

Jon measured roughly 200 ms glass-to-glass in stock mode and 300 ms in Solo-NG mode.

## Stock configuration (dumped from both devices)

There is no `vid_run`. The stock video comes from two compiled programs, started from `/etc/inittab`:

| Device | inittab | Program | Source (OpenSolo) |
|---|---|---|---|
| Solo | `VID:4:respawn:vidlaunch` | `/usr/bin/vidlaunch` | `sololink/flightcode/video/vid/vidlaunch.cpp` |
| Controller | `HDMI:4:respawn:hdmiout` | `/usr/bin/hdmiout` | `sololink/flightcode/video/hdmi/hdmiout.c` |

`/etc/sololink.conf` `[video]` is the same on both devices:

```
videoMinFR=24
videoMaxFR=24
videoMinBR=800000
videoMaxBR=1800000
videoFRStep=5
videoBRStep=100000
varStreamRes=True
cropRecordRes=True
```

Stock Solo pipeline (vidlaunch.cpp; framerate fixed, so variable-bitrate mode, starting at the 1.8 Mbps maximum):

```
mfw_v4lsrc                      (no properties: queue-size 6, the default)
! video/x-raw-yuv,width=<capture>,height=<capture>
! mfw_ipucsc                    (IPU scales and converts)
! video/x-raw-yuv,format=I420,width=1280,height=720
! vpuenc codec=6 framerate-nu=24 force-framerate=1 seqheader-method=3 bitrate=1800000
! rtph264pay config-interval=1 pt=96
! udpsink host=10.1.1.1 port=5550 qos-dscp=32
```

The bitrate steps down when Wi-Fi retries go above 200/s. The SPS/PPS also go out of band on UDP 5551.

Stock controller pipeline (hdmiout.c):

```
udpsrc port=5600 caps=application/x-rtp,...,sprop-parameter-sets=<from 5551>
! rtph264depay
! vpudec low-latency=1
! mfw_isink
```

There are no `queue` elements in either pipeline.

## Solo-NG pipeline (before 2026-12-04 18:00)

Solo, `start-air.sh`:

```
mfw_v4lsrc fps-n=30
! video/x-raw-yuv,width=1920,height=1080
! mfw_ipucsc
! vpuenc codec=6 bitrate=4000000 gopsize=30 framerate-nu=30 force-framerate=true seqheader-method=3
! rtph264pay pt=96 mtu=1400 config-interval=1
! udpsink 127.0.0.1:5602 -> wfb_tx (k=8 n=12, MCS 1, 24 Mbps legacy rate)
```

Controller, `start-video.sh`:

```
wfb_rx -> udpsrc port=5600 buffer-size=2 MB
! rtph264depay
! vpudec framedrop=false dis-reorder=true
! mfw_v4lsink sync=false
```

## Where the extra time goes

These numbers are estimates from the pipelines, not per-stage measurements. GStreamer 0.10 on these devices has no latency tracer, so only an A/B test of each change can confirm them.

| Difference | Stock | Solo-NG | Likely extra latency |
|---|---|---|---|
| Decoder mode | `vpudec low-latency=1` | not set: vpudec holds decoded frames before output | **largest, about 2-3 frames (65-100 ms)** |
| Display sink | `mfw_isink` (IPU) | `mfw_v4lsink` (V4L2 output, queues buffers for display) | about 1-2 frames (33-66 ms) |
| Encoded size | 1280x720, scaled in the IPU | 1920x1080, then scaled back to 720p by the sink | 2.25x pixels to encode and decode, about 10-25 ms |
| Capture buffers | 6 (default) | 6 (default) | no difference |
| Frame rate | 24 fps (42 ms/frame) | 30 fps (33 ms/frame) | Solo-NG is about 9 ms faster here |
| Radio | Wi-Fi with retries | wfb-ng: data packets are passed on as they arrive; only a lost packet waits for its FEC block | small (under 10 ms without loss) |

In Phase 3 `low-latency` was turned off because it dropped frames at 12 Mbps with the test sender on the same CPU. At 4 Mbps from the Solo that may not happen.

## Settings (defaults since 2026-12-04 18:15; backups `*.bak-latency` on both devices)

Jon asked to fix all three differences. They are now the defaults:

| Setting | Where | Default | Old value |
|---|---|---|---|
| `VPUDEC_OPTS` | controller `etc/openipc.conf` | `low-latency=true framedrop=false dis-reorder=true` | without `low-latency=true` |
| `VIDEO_SINK` | controller `etc/openipc.conf` | `mfw_isink` | `mfw_v4lsink` |
| `VIDEO_QUEUE` | Solo `etc/air.conf` | 3 | 6 |
| `VIDEO_OUT_WIDTH` / `VIDEO_OUT_HEIGHT` | Solo `etc/air.conf` | `1280` / `720` (IPU scaling, as stock) | "" (encode 1920x1080) |

## Result and radio queueing (18:25)

With the four changes Jon measured 270 ms (was 300; stock 200). The logs confirm `mfw_isink` ran (the old
`mfw_v4lsink` reported "hardware buffer : 9") and the Solo encoder ran 4 min without stopping.

The Solo's `wfb_tx-video` TX_ANT lines give injection latency per second (`injected:dropped:min:avg:max`, us). Over
240 s: mean 0.3 ms, but the worst packet of each second waited a median **55 ms** (18 s over 100 ms, worst 428 ms).
That is a keyframe (once a second, GOP 30) plus 50% FEC queueing behind the fixed 24 Mbps injection rate. Stock
SoloLink sends 1.8 Mbps at ~65 Mbps. Jon chose not to trade range for this, so `INJECT_RATE` stays 24 and
`VIDEO_BITRATE` went from 4 to 2.5 Mbps (18:3x).

## Adaptive FEC (19:1x)

At 2.5 Mbps Jon measured 260 ms (FEC ~12/s rebuilt, 0 lost). Jon asked for the FEC ratio to follow the link.

- Controller `rc_bridge.py` `FecAdapter`: one decision per `wfb_rx-video.log` PKT line (1/s). Rate = rebuilt / received.
  Levels `FEC_LEVELS="8/9 8/10 8/12 8/14"`, start `8/12`. Up one level when the rate passes 40% of the level's
  redundancy, up to at least 8/12 on any lost packet; down one level after 10 s below 20% of the lower level's
  redundancy, never within 20 s of a step up, and the 2 s after a step down are skipped (new FEC session).
  No video for 3 s: back to 8/12. Sent as COMMAND_LONG `MAV_CMD_USER_2` (31011, k, n) to compid 191, every 2 s.
- Solo `mav_serial.py`: applies it with `wfb_tx -C VIDEO_CTL_PORT` (`CMD_SET_FEC`, wfb-ng `tx_cmd.h`) only on a change,
  checks with `CMD_GET_FEC` every 5 s (a restarted wfb_tx is put back), and returns to the air.conf k/n when no RC,
  heartbeat or command has come up the link for `FEC_REVERT_S` (3 s). Not passed to the Pixhawk; never touches RC.
- OSD: the current k/n in blue next to the dBm.
- Tests: adapter simulation (bench 4.8% rebuilt -> 8/10; 2% -> 8/9; 12% -> back up; lost -> 8/14; no video -> 8/12);
  mav_serial.py against a fake wfb_tx control port on a pty (set, invalid refused with ACK 2, restart re-applied,
  revert after 3 s quiet).

## Pixelation, input buffer and channel (19:2x-20:0x)

| Run | Latency (Jon) | Solo wfb_tx dropped | Radio stalls >50 ms | Lost at the controller |
|---|---|---|---|---|
| adaptive FEC, 160 KB input buffer, ch 6 | 190 ms, pixelation | 575 in 7 min (bursts up to 101) | 30% of seconds | 150 / 7 min |
| 1 MB input buffer (`VIDEO_TX_RCVBUF`), ch 6 | 190-260 ms, solid | 0 | 72 of 244 s (7 over 100 ms) | 149 / 6 min |
| 1 MB, ch 1 | 190-260 ms, solid | 0 | 8 of 250 s (none over 100 ms) | 46 / 6 min |

- The pixelation was the Solo's wfb_tx UDP input queue overflowing during injection stalls (`PKT` dropped column;
  `TX_ANT` dropped stayed 0). `bin/udpq_log.py` shows the 1 MB buffer holds ~1 packet most of the time and peaks at
  100-250 KB right after a stall, so its size adds no standing latency.
- Channel 6 had a -25 dBm AP next to the bench. Channel 1 cut stalls ~9x and loss ~3x but not the latency, so the
  remaining 190-260 ms spread is in the video pipeline (likely the once-a-second keyframe), not the radio.

## 60 fps

The camera's HDMI input is 1920x1080 (vidlaunch logs `new size: 1920x1080`). Its frame rate isn't logged. At 60 fps every
frame that waits in a buffer costs 16.7 ms instead of 33 ms, so the same buffering costs about half the time. That only
works if the camera outputs 60 fps over HDMI. It also doubles the VPU encoder's work, and the bench Solo already reaches
the 96 C heat guard in about 8 minutes at 30 fps. Try `VIDEO_FPS=60` only after the 720p30 result is measured.

Each setting applies at the next switch to Solo-NG.
