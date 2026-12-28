# Cockpit video from the controller

`build/cockpit_video` (C, one file) sends the Solo's live video from the controller to a browser, for the Cockpit page of
Solo Web Utility once that page runs on the controller. Started 2026-12-16 (Jon: "start with it in C").

**In the controller package since 2026-12-16, installed and working on `SoloLink_XXXXXX`.** `mode_watch.py` runs it in stock SoloLink mode once a Solo is paired
and stops it in OpenIPC mode. `COCKPIT_VIDEO=0` in `openipc.conf` turns it off. Log: `/log/solo-openipc/cockpit_video.log`. The Cockpit page only uses it
with the changed `cockpit.js` (Solo Web Utility); without that it keeps getting its video from the Solo.

## Why on the controller

Today the Cockpit's video goes Solo -> controller -> Solo -> controller -> phone. The middle two trips use the same link as the
sticks. The controller already has the video, so from there it goes straight to the phone.

## How it works

- The Solo's video arrives on the controller on UDP 5550 for the stock `app_streamer`. `cockpit_video` reads a copy of those
  packets with a packet socket, as `sprop_fill.py` does. HDMI and Solex keep working, and it doesn't take the single
  app slot (TCP 5502) the Utility needs today.
- It puts the H.264 together again and sends it over HTTP on port 8090, with the same addresses and answers as the Utility:
  `/api/video/h264`, `/api/video/status`, `/api/video/restart`.
- No viewer: it reads no packets. Low priority (`nice` 10), so the sticks go first.
- A viewer that falls 8 pictures behind skips to the next keyframe. Up to 4 viewers.
- A video unit that lost a packet is left out whole, as in the Utility.

**Password.** There is one login, the website's on this controller (`site-server.md`). The browser sends its login token to the controller too, and
`cockpit_video` asks `site_server` if it is valid (`GET http://127.0.0.1:8094/api/auth/check`). No token or a wrong one: 401. No answer
within 3 seconds: 503, no video. The check is made when the video starts, so logging out doesn't stop a stream that
is already running. `--no-auth` is for the tests and the bench script only.

**The page.** Solo Web Utility changes `static/cockpit.js`: it asks
`http://10.1.1.1:8090` first and falls back to the Solo's video when the controller doesn't answer or has no video. It tries the
controller again after a minute. Tested on the PC in Chrome with the real Utility and a pretend Solo and controller.
## Tests

- PC: `make test` in `build/cockpit_video` (Linux, root, ffmpeg): a pretend Solo, packet loss, double packets, encoder restart,
  a slow viewer, junk data.
- Controller: `python scripts/host/bench-cockpit-video.py`, **props off**, Solo paired and video on HDMI. It measures processor
  use and the gaps between stick packets with 0, 1 and 2 viewers. It only uses `/tmp` and cleans up after itself.

## Bench result, 2026-12-16

Controller `SoloLink_XXXXXX` (stock mode, Solo Web Utility's HDMI overlay running), Solo connected, PC close by, 20 s per step,
two runs. Video about 2.6 Mbit/s per viewer.

| | Whole processor, run 1 | Run 2 | Video server itself | Longest stick gap, run 1 / 2 |
|---|---|---|---|---|
| Nothing extra | 21.1 % | 14.7 % | - | 22.6 / 22.1 ms |
| Server on, no viewer | 39.4 % | 16.6 % | 0.0 % | 22.5 / 24.0 ms |
| 1 viewer | 32.2 % | 18.0 % | 2.1 / 2.0 % | 23.3 / 24.9 ms |
| 2 viewers | 33.1 % | 18.8 % | 3.5 / 3.5 % | 23.3 / 22.8 ms |

- Stick packets: 1001 in each 20 s step, 50 per second, median gap 20.0 ms. No video packets lost, no skips.
- Video waits 1.3 to 1.6 ms on average in the server, 42 ms at most.
- Run 1 had extra load from something not identified; it was highest with no viewer, when the server itself used 0.0 %.
- Not measured: the delay on the screen, HDMI smoothness, weak signal, phones, and when stick packets reach the Solo (the gaps
  are from when the controller sends them).

## Trial with a phone, 2026-12-16

Same controller and its Solo, props off, program run from `/tmp`, changed `cockpit.js` on the Solo; both put back afterwards.

- Jon: it works, about 200 ms in total from the camera to the phone.
- First try: black. Every keyframe was relabelled as IDR. The Solo's keyframes are I slices (NAL type 1, about one a second, none
  IDR), and a relabelled one can't be decoded right. Now only a viewer's first one is, as in Solo Web Utility, so the picture can
  be wrong until the next keyframe. Chrome's software decoder refuses even that one, also on the Utility's own route. Writing a
  proper IDR slice header would fix both.
- Two viewers (phone and PC): stick packets 50 per second, median gap 20.0 ms, longest 23.9 ms. The server used 2 to 2.6 % of the
  processor. The whole controller was 38 to 41 % busy (about 46 % in the 20 s of the stick test), and 27 to 30 % just after
  everything was put back. The bench run had shown 19 % with two viewers; the difference is not in any program, so probably Wi-Fi
  and interrupts.
