# hdmi_osd (Solo-NG panel OSD)

SoloWebUtility2's HDMI overlay (`bin/hdmi_osd/hdmi_osd.tar.gz` v0.7 in that project, GPLv3, font Inter under SIL OFL 1.1)
with the Solo-NG additions listed at the top of `hdmi_osd.c`. See `docs/osd.md`.

    make          native build, for previews (scripts/host/hdmi-osd-preview.py)
    make arm      static armhf build for the controller -> hdmi_osd.arm (scripts/host/deploy-osd.cmd copies it)

Needs (WSL Ubuntu): gcc, gcc-arm-linux-gnueabihf, python3-pil, fonts-inter (`font_atlas.h` is baked from it).
