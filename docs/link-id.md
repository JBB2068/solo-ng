# Link ID and more than one camera

WFB-NG puts a link ID (0..16777215) in every packet. A receiver drops packets with another ID
before it even tries the key, so two flyers on the same channel with different link IDs never
see each other's video, telemetry or sticks (they still share the channel's airtime).

## A link ID of its own (Jon, 2026-12-15)

- A new install (`package/controller/install.sh` with no earlier settings) picks a random link ID,
  never OpenIPC's default 7669206, and writes it to `etc/openipc.conf`. Nobody is asked.
- A camera the setup program flashes gets the controller's link ID (it reads `LINK_ID` there).
- Updates keep the link ID they have, so older installs stay on 7669206 with their cameras.
  The phone page (Radio link, **New**) and the HDMI menu (Ground station, **New link ID**) make a
  new one. In camera mode, Save moves the camera to it over the link first, as with a new channel.
- A camera set up by hand needs the same number: the phone page's "Air unit" snippet shows it.
- You can still type any link ID, for example to share one with another controller.

## More than one camera

`etc/cameras.json` (from `bin/camera.py`) lists the cameras the controller knows, each with its own
name, link ID, channel and width. The active one is what `openipc.conf` and `etc/camera-link.conf`
hold. There is no file until a second camera is added, and with one camera nothing extra is shown.

- **Add another camera** (phone page, Radio link): a name; it gets a new random link ID and a
  channel no other camera uses, and becomes the active one. Then set that camera up with the setup program or
  by hand from the Air unit snippet.
- **Camera** choice (phone page Radio link, HDMI menu Ground station; only with 2 or more): the
  controller's radio moves to that camera's link ID / channel / width. Nothing is sent to a camera.
  Refused while the vehicle is armed.
- **Remove** forgets a camera that isn't the active one. Back to one camera, the file goes.
- When the active camera is moved (new channel or link ID), its entry follows.

The link ID keeps their packets apart, but two cameras on one channel still share its airtime:
powered next to each other, both pictures break up (Jon, 2026-12-15). So each camera also gets
its own channel. Both can then stay powered.
