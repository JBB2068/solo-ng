# /opt/solo-openipc/bin/camera_fw.py  (stock Python 2.7 on Artoo)
#
# Which OpenIPC WFB-NG firmware belongs on which camera. Used by camera_flash.py and the settings page.
#   The chip comes from the camera's U-Boot setting "soc". `ipcinfo --chip` says ssc33x for both chips
#   and must not be used to tell them apart.
#   A camera that runs a board build (BUILD_PLATFORM=ssc338q_wfbng_runcam-wifilink) gets that board's
#   build again: its sysupgrade refuses the generic one.
import hashlib
import os
import re
import tarfile

DIR = "/log/solo-openipc/camera-fw"
CHIPS = {"ssc30kq": "Eachine Sphere Link", "ssc338q": "RunCam WiFiLink and others"}
NAME = re.compile(r"^(?:openipc\.(ssc30kq|ssc338q)-nor-wfbng|(ssc30kq|ssc338q)_wfbng_[a-z0-9-]+-nor)\.tgz$")


class BadFirmware(Exception):
    pass


def chip_of(name):
    """The chip an archive with this name is for, or None if it is no firmware we know."""
    m = NAME.match(name)
    return (m.group(1) or m.group(2)) if m else None


def archive_for(soc, platform):
    """The archive name for a camera. BadFirmware if it isn't clear which camera it is."""
    soc, platform = soc.strip(), platform.strip()
    if soc not in CHIPS:
        raise BadFirmware("unknown chip %s" % (soc or "(none given)")[:16])
    if platform and platform.split("_")[0] != soc:
        raise BadFirmware("chip %s, but runs %s" % (soc, platform[:24]))
    name = platform + "-nor.tgz" if platform.count("_") >= 2 else "openipc.%s-nor-wfbng.tgz" % soc
    if chip_of(name) != soc:
        raise BadFirmware("no firmware for %s" % platform[:24])
    return name


def images(chip):
    return "uImage." + chip, "rootfs.squashfs." + chip


def unpack(path, name, dest=None):
    """Checks an archive against its name and its own .md5sum files; with dest, also unpacks it there.
    Returns {image name: md5}."""
    chip = chip_of(name)
    if not chip:
        raise BadFirmware("not a camera firmware name: %s" % name[:60])
    sums = {}
    try:
        tf = tarfile.open(path, "r:gz")
        try:
            files = dict((re.sub(r"^\./", "", m.name), m) for m in tf.getmembers() if m.isfile())
            for n in images(chip):
                if n not in files or n + ".md5sum" not in files:
                    raise BadFirmware("%s is missing in the archive" % n)
                want = tf.extractfile(files[n + ".md5sum"]).read().decode('ascii', 'replace').split()[:1]
                src, h = tf.extractfile(files[n]), hashlib.md5()
                out = open(os.path.join(dest, n), "wb") if dest else None
                try:
                    while True:
                        b = src.read(65536)
                        if not b:
                            break
                        h.update(b)
                        if out:
                            out.write(b)
                finally:
                    if out:
                        out.close()
                if want != [h.hexdigest()]:
                    raise BadFirmware("%s is damaged" % n)
                sums[n] = h.hexdigest()
        finally:
            tf.close()
    except (tarfile.TarError, EOFError, IOError, OSError) as e:
        raise BadFirmware("the archive can't be read: %s" % e)
    return sums


def staged():
    """Names of the archives on the controller."""
    try:
        return sorted(n for n in os.listdir(DIR) if chip_of(n))
    except OSError:
        return []
