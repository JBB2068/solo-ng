#!/bin/sh
# Queue an STM32 (artoo) firmware for the controller's own boot-time updater.
#   sh flash-artoo.sh ng4       Solo-NG build 4.0.0-ng4: ng3 with the stock "waiting for Solo"
#                               screen and a small NG tag with the Solo-NG version (boot.sh) at the bottom right
#   sh flash-artoo.sh ng3       Solo-NG build 4.0.0-ng3: ng2, but 0.0V is shown too (bench supply)
#   sh flash-artoo.sh ng2       Solo-NG build 4.0.0-ng2: ng1 + vehicle battery voltage
#                               next to the satellite count (patches/0002-vehicle-voltage.patch)
#   sh flash-artoo.sh ng1       Solo-NG build 4.0.0-ng1: branding + full-screen text page
#                               (built from source, build/artoo-fw/; screen_page.py uses it)
#   sh flash-artoo.sh solo-ng   Solo-NG boot logo + "Solo-NG GS" idle screen (stock code)
#   sh flash-artoo.sh stock     stock Open Solo 4.0.0 (artoo_4.0.0.bin)
#   sh flash-artoo.sh openipc   previous build: OpenIPC logo + "OpenIPC GS" (if still staged)
# then reboot. /etc/rcS.d/S60updateArtoo.sh (checkArtooAndUpdate.py) flashes
# /firmware/artoo_*.bin over /dev/ttymxc1 via the STM32's ROM bootloader when
# its version differs from the running one, then moves it to /firmware/loaded/.
# Pages 0-126 are erased; the last 2 KB page (stick calibration) is kept.
# Log: /log/3dr-stm32.log. Keep the controller on a charged battery or charger.
set -e
FW=/opt/solo-openipc/firmware
case "$1" in
ng4)     f=artoo_4.0.0-ng4.bin;     md5=c05f37f66eb658d9f760598eae4eea5e ;;  # stock waiting screen + NG tag
ng3)     f=artoo_4.0.0-ng3.bin;     md5=708195f4080d0dad92865857119c89a9 ;;  # + 0.0V shown
ng2)     f=artoo_4.0.0-ng2.bin;     md5=7003e616270369e8fccf82555833e0aa ;;  # + vehicle voltage
ng1)     f=artoo_4.0.0-ng1.bin;     md5=1ee55ff7a0fd8d81c54d43d7be316ffb ;;  # + text page
solo-ng) f=artoo_4.0.0-solo-ng.bin; md5=cd1072df48e08516a4d6001de05e127b ;;  # boot logo + idle screen
stock)   f=artoo_4.0.0.bin;         md5=076f39e948b9e67ce8ad4df2229082e7 ;;
openipc) f=artoo_4.0.0-openipc.bin; md5=7e430e1cbca9d147f36b9f5ee2f5bb1f ;;  # superseded
*) echo "usage: $0 ng4|ng3|ng2|ng1|solo-ng|stock|openipc"; exit 1 ;;
esac
echo "$md5  $FW/$f" | md5sum -c -
ls /firmware/artoo_*.bin 2>/dev/null && { echo "a firmware is already queued in /firmware; remove it first"; exit 1; }
# A same-named file in loaded/ would be overwritten by the updater's rename; keep it.
cp $FW/$f /firmware/$f.tmp && mv /firmware/$f.tmp /firmware/$f
sync
echo "queued /firmware/$f (running: $(cat /STM_VERSION)); reboot to flash"
