# One web address: http://10.1.1.1/

`bin/web_front` (C, `build/web_front`) answers on the controller's port 80. It is step 3 of moving Solo Web Utility to the
controller ([design](https://claude.ai/artifact/T97eqYFeVJnZs2KRYuhysC)).

| Opened | Gets |
|---|---|
| `http://10.1.1.1/` | the website, from this controller (`site-server.md`), also while the Solo is off |
| its firmware, gimbal, logs, Wi-Fi and pairing requests | the Solo's part, passed on byte for byte |
| its Parameters and calibration requests | `param-server.md` |
| its Cockpit requests | `cockpit-server.md`, `cockpit-video.md` |
| `http://10.1.1.1/controller` | the controller's own settings page (`settings-page.md`, port 8080) |
| `http://10.1.1.1/` in OpenIPC mode | the settings page: there is no Solo |

- **Solo restarting:** the pages' own requests are cut off, as when they talk to the Solo itself, so their "wait until it is back" works.
- **Updating Open Solo:** works from this address. A Full Install erases the controller; the Solo puts its programs back (`site-server.md`).
- **Wrong passwords** are counted per address. Everyone who comes through the controller shares one count.
- `WEB_FRONT=0` in `openipc.conf` gives `http://10.1.1.1/` back to the settings page from the next start. Log: `/log/solo-openipc/web_front.log`.

## Tests

- `make test` in `build/web_front` (Linux): 18 tests with a made-up Solo, with memory checks on.
- 2026-12-16, real Utility 1.3.2 behind it on a PC, in a closed-off network: all 31 files identical to the direct ones, login,
  parameters and cockpit pages work in a browser, and it recovers when the Utility restarts.
- 2026-12-16 on `SoloLink_XXXXXX` (package 20261216-380e109): both addresses, `/controller` and port 8080 answer. `web_front` used 4-6 % of the processor with the Cockpit open on a phone through `http://10.1.1.1/` (about 33 requests a second); the whole controller 41-46 % busy, 72 % with three test pages on top. Sticks stayed at 50 a second. Single late packets: longest gap 25-45 ms in four 20 s runs, 68 ms once in a 10 s run (30 ms or less before).
