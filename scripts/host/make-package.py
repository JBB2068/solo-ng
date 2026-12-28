#!/usr/bin/env python3
# make-package.py   (PC, Python 3, run from the repo root)
# Builds build/out/package/solo-ng-controller-VERSION.tar.gz: everything a 3DR Solo
# controller on Open Solo 4.0.0 needs, with install.sh / uninstall.sh (package/controller/).
# With --solo-os (80 MB more, -full in the name): also the files that put Open Solo on a new Solo
# (build/out/solo-os, make-solo-os.py). Without them an update keeps the ones already on the controller.
# No radio keys and no personal settings go in; install.sh takes those separately.
# Built files come from build/out (not in git): bin/ from the WFB-NG build, controller/
# for hdmi_osd, dvr_rec, wfb_tun, tun.ko, splash and the stock STM32 firmware.
import hashlib
import io
import subprocess
import sys
import tarfile
import time
from pathlib import Path

PUBLIC_KEY = "files/share/openipc-default-key.bin"
PUBLIC_MD5 = "24767056dc165963fe6db7794aee12cd"
TREE = Path("target-root/opt/solo-openipc")
SKIP = {"bin/.gitkeep", "keys/.gitkeep", "bin/fake_solo_heartbeat.py"}
TARGET = ["install-boot-default.sh", "install-boot-splash.sh", "flash-artoo.sh"]
BUILT = {
    "bin/wfb_rx": "build/out/bin/wfb_rx", "bin/wfb_tx": "build/out/bin/wfb_tx",
    "bin/wfb_keygen": "build/out/bin/wfb_keygen", "bin/wfb_tx_cmd": "build/out/bin/wfb_tx_cmd",
    "bin/dropbearmulti": "build/out/bin/dropbearmulti",
    "bin/hdmi_osd": "build/out/controller/bin/hdmi_osd",
    "bin/rc_tx": "build/out/controller/bin/rc_tx",
    "bin/dvr_rec": "build/out/controller/bin/dvr_rec",
    "bin/cockpit_video": "build/out/controller/bin/cockpit_video",
    "bin/web_front": "build/out/controller/bin/web_front",
    "bin/wfb_tun": "build/out/controller/bin/wfb_tun",
    "lib/tun.ko": "build/out/controller/lib/tun.ko",
    "share/solo-drone.tar.gz": "build/out/controller/share/solo-drone.tar.gz",    # make-drone-package.py
    "share/solo-drone.version": "build/out/controller/share/solo-drone.version",
    "share/solo-drone.md5": "build/out/controller/share/solo-drone.md5",
    "share/solo-ng.fb.gz": "build/out/controller/share/solo-ng.fb.gz",
    "firmware/artoo_4.0.0-ng4.bin": "build/out/artoo_4.0.0-ng4.bin",
    "firmware/artoo_4.1.0-ng1.bin": "build/out/artoo_4.1.0-ng1.bin",
    "firmware/artoo_4.0.0.bin": "build/out/controller/firmware/artoo_4.0.0.bin",
}
SITE = Path("build/out/controller/share/site")                                   # the website: make-drone-package.py
OWN = ["install.sh", "put-back.sh"]        # also installed, so that a controller can pack itself (own-package.sh)
OS_DIR = Path("build/out/solo-os")
TEXT = {".sh", ".py", ".conf", ".html", ""}


def git(*a):
    return subprocess.run(("git",) + a, capture_output=True, text=True, check=True).stdout.strip()


def tracked(tree, skip=()):
    out = {}
    for f in git("ls-files", tree.as_posix()).split("\n"):
        rel = Path(f).relative_to(tree).as_posix()
        if rel not in skip:
            out["files/" + rel] = Path(f).read_bytes()
    return out


def pack(name, files, built, version):
    files = {k: v.replace(b"\r\n", b"\n") if Path(k).suffix in TEXT else v for k, v in files.items()}
    missing = [src for src in built.values() if not Path(src).is_file()]
    if missing:
        sys.exit("missing built files:\n  " + "\n  ".join(missing))
    for rel, src in built.items():
        files["files/" + rel] = Path(src).read_bytes()

    # Never ship keys: not by name, and not by content. The one exception is the public key
    # every OpenIPC camera comes with (OpenIPC/firmware, wifibroadcast-ng/files/drone.key).
    if files.get(PUBLIC_KEY) and hashlib.md5(files[PUBLIC_KEY]).hexdigest() != PUBLIC_MD5:
        sys.exit("%s is not OpenIPC's public key" % PUBLIC_KEY)
    keys = {p.read_bytes() for p in Path("config/keys").glob("*.key")} if Path("config/keys").is_dir() else set()
    for k, v in files.items():
        if k != PUBLIC_KEY and (k.endswith(".key") or "/keys/" in k or b"PRIVATE KEY" in v[:200]
                                or any(x in v for x in keys if x)):
            sys.exit("refusing to pack a key: " + k)

    files["VERSION"] = (version + "\n").encode()
    files["MANIFEST.md5"] = "".join("%s  %s\n" % (hashlib.md5(v).hexdigest(), k)
                                    for k, v in sorted(files.items())).encode()
    out = Path("build/out/package")
    out.mkdir(parents=True, exist_ok=True)
    tgz = out / ("%s-%s.tar.gz" % (name, version))
    with tarfile.open(tgz, "w:gz", format=tarfile.GNU_FORMAT) as tar:
        for k in sorted(files):
            ti = tarfile.TarInfo(name + "/" + k)
            ti.size = len(files[k])
            ti.mode = 0o755 if k.endswith(".sh") or k.startswith("files/bin/") else 0o644
            ti.mtime = int(time.time())
            tar.addfile(ti, io.BytesIO(files[k]))
    print("%s  %d files, %d KB" % (tgz.as_posix(), len(files), tgz.stat().st_size // 1024))


def main():
    dirty = "-dirty" if git("status", "--porcelain", "--untracked-files=no") else ""
    version = "%s-%s%s" % (time.strftime("%Y%m%d"), git("rev-parse", "--short", "HEAD"), dirty)
    full = sys.argv[1:] == ["--solo-os"]
    if sys.argv[1:] and not full:
        sys.exit("usage: make-package.py [--solo-os]")
    merge = Path("package/controller/merge_conf.py").read_bytes()

    files = tracked(TREE, SKIP)
    for f in TARGET:
        files["files/" + f] = Path("scripts/target", f).read_bytes()
    for f in ("install.sh", "uninstall.sh"):
        files[f] = Path("package/controller", f).read_bytes()
    files["merge_conf.py"] = merge
    for f in OWN:
        files["files/share/own/" + f] = Path("package/controller", f).read_bytes()
    files["files/share/own/merge_conf.py"] = merge
    if not (SITE / "index.html").is_file():
        sys.exit("missing %s: run make-drone-package.py" % SITE)
    site = {"share/site/" + p.relative_to(SITE).as_posix(): p.as_posix() for p in SITE.rglob("*") if p.is_file()}
    if full:
        if not (OS_DIR / "MANIFEST.md5").is_file():
            sys.exit("missing %s: run make-solo-os.py" % OS_DIR)
        files.update(("solo-os/" + p.name, p.read_bytes()) for p in OS_DIR.iterdir())
    pack("solo-ng-controller", files, dict(BUILT, **site), version + ("-full" if full else ""))


if __name__ == "__main__":
    main()
