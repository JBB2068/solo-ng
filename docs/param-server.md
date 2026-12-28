# Parameters and presets on the controller

`bin/param_server.py` answers Solo Web Utility's parameter requests on the controller. It is the first part of step 4 of moving
Solo Web Utility to the controller ([design](https://claude.ai/artifact/T97eqYFeVJnZs2KRYuhysC)). The pages stay the same.

```
browser -> web_front (10.1.1.1:80) -> /api/params...  -> param_server (127.0.0.1:8092) -> UDP 10.1.1.10:14560 -> Cube
                                   -> everything else -> site-server.md
```

- **Same code:** `lib/swu/param_mgr.py` and `presets.py` are the Utility's own files, unchanged. Reading, writing, checking each value
  against the Cube and the names for older ArduCopter versions work as before. Replace both together when the Utility changes them.
- **Here:** list, search, export, import, read all, save, presets, restoring all defaults, and calibration (`calib_mgr.py`, `param_reset.py`).
- **Login:** `site_server` is asked about every request, so there is one password.
- **Other jobs:** changes wait while the Solo updates the gimbal or restores defaults, as before. New: one parameter job at a time.
- **Link to the Cube:** the stock `telem_forwarder` on the Solo treats every address that sends to UDP 14560 as one more telemetry
  client for 10 seconds (`sololink/flightcode/telem/telem_forward.cpp`). `telem_ctrl` keeps its own link. During a job the telemetry
  goes over the Wi-Fi twice.
- **Only that one address is used.** `param_mgr.py` also knows addresses for programs on the Solo. One of them is port 14550, where the
  controller's `telem_ctrl` gets its telemetry, so `param_server.py` replaces the whole list.
- **List:** `/log/solo-openipc/params/solo.param`. The first time it is taken over from the Solo.
- **Memory:** pymavlink is loaded when the first job needs it, not at the start. On the PC with the controller's own Python (heap):
  at the start 5.6 MB instead of 11.1 (Open Solo 4.0.0) and 16.7 MB (4.1.0); after the first job 9.2 and 15.2 MB. On 4.1.0's first
  build it was 72 MB, because Python compiled the MAVLink2 messages again at every start.
- **MAVLink2:** on Open Solo 4.1.0 and newer the presets no longer warn about `SERIAL1_PROTOCOL` 2, and "restore all defaults" leaves it at 2 (the Cube's own default there). Before 4.1.0 it still puts it back to 1. `param_reset.py` itself is unchanged: `param_server.py` gives it the list (`solo_essentials`).
- **Off:** `PARAM_SERVER=0` in `openipc.conf` from the next start: the page then has no parameters. Log: `/log/solo-openipc/param_server.log`.

## Tests

- `scripts/host/test-param-server.py` (Linux, Python 3 with pymavlink): 26 tests with a made-up Solo login and telemetry port and 930
  parameters: with and without MAVFTP, lost packets, refused values, old ArduCopter names, presets, login, other jobs, Solo away.
- 2026-12-16, real Utility 1.3.2 on a PC in a closed-off network: every request sent to both addresses gave the same status, headers
  and answer. One preset differed as expected: the first run had already cleared the camera switch that the second looked for. The
  simulated Cube lacks many parameters, so most of the 12 presets were compared on how they report that. The Parameters page reads, saves and applies a preset in a browser.
- 2026-12-16 on `SoloLink_XXXXXX` (package 20261216-653cee4), disarmed, with the service's own code: all 1087 parameters read from the
  Cube three times, in 7.7, 19.4 and 5.4 s. The second time MAVFTP gave up and the slower list took over, also complete. Controller 58 %
  busy while reading, 27 % before. Sticks 49.9 a second, longest gap 45 ms (28.6 ms after). The service uses 15 MB of memory.
- 2026-12-16 19:47 UTC: Jon used the Parameters page there and said it looks good. His log shows the list read twice (1087 parameters).
- Not seen on the controller yet: a successful save or preset.
