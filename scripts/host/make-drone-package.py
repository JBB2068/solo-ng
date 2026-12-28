#!/usr/bin/env python3
# make-drone-package.py SOLOWEBUTILITY_REPO [COMMIT]   (PC, Python 3, run from this repo's root)
# Builds both parts of Solo Web Utility from a commit of the SoloWebUtility repository (default HEAD):
#   build/out/controller/share/site/    the website's files, for the controller (bin/site_server.py)
#   build/out/controller/share/solo-drone.tar.gz, .version, .md5
#                                       the drone package: what has to run on the Solo, with package/drone/
# Both go into the controller package (make-package.py); the controller installs the drone package on the
# Solo (bin/drone_pkg.py).
# The Cube's parameter defaults and 4.7.3 firmware go along in shipped_firmware/: at its start the Solo's part
# replaces older shipped copies of them in /log/firmware (flash_mgr.refresh_firmware_store).
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

# the Utility's own files that the Solo's part needs, unchanged
FILES = ["compat.py", "wifi_mgr.py", "flash_mgr.py", "pair_mgr.py", "cockpit_mgr.py", "version_mgr.py",
         "arducopter_builder.py", "version.json", "bin/apj_tool.py", "bin/cube_bootloader.py", "bin/pixhawk.py",
         "bin/uploader.py", "modules/controller_ssh.py", "modules/log_viewer/log_viewer_api.py",
         "modules/log_viewer/cube_sd.py"]
FIRMWARE = ["Solo.param", "SoloGreen.param", "arducopter_CubeSolo_4.7.3.apj", "arducopter_CubeGreen_4.7.3.apj"]
DIRS = ("bin/gimbal_update/", "bin/golden_update/")
# ours, from package/drone/
OWN = {"solo_web_app.py": "solo_web_app.py", "auth.py": "auth.py", "controller_keep.py": "controller_keep.py",
       "modules/telemetry.py": "telemetry.py"}
SKIP_EXT = (".pyc", ".pyo", ".apk", ".idsig", ".exe", ".dll")
TEXT = (".py", ".sh", ".js", ".css", ".html", ".json", ".conf", ".param")
OUT = Path("build/out/controller/share")


def main():
    repo, ref = sys.argv[1], (sys.argv[2:] or ["HEAD"])[0]

    def git(*a):
        return subprocess.run(("git", "-C", repo) + a, capture_output=True, check=True).stdout
    sha, stamp = git("log", "-1", "--format=%h %ct", ref).decode().split()
    files, site = {}, {}
    for f in git("ls-tree", "-r", "--name-only", ref).decode().splitlines():
        solo, page = f in FILES or f.startswith(DIRS), f.startswith("static/") or f == "version.json"
        if (solo or page) and not f.lower().endswith(SKIP_EXT):
            d = git("cat-file", "blob", "%s:%s" % (ref, f))
            d = d.replace(b"\r\n", b"\n") if f.endswith(TEXT) else d
            if solo:
                files["files/" + f] = d
            if page:
                site[f[7:] if f.startswith("static/") else f] = d
    missing = [f for f in FILES if "files/" + f not in files]
    if missing or "index.html" not in site:
        sys.exit("not in that commit: " + ", ".join(missing or ["static/index.html"]))
    files["files/modules/__init__.py"] = b""
    for f in FIRMWARE:
        files["files/shipped_firmware/" + f] = git("cat-file", "blob", "%s:firmware/%s" % (ref, f)).replace(b"\r\n", b"\n")
    ours = {"files/" + k: v for k, v in OWN.items()}
    ours.update((f, f) for f in ("install.sh", "uninstall.sh", "common.sh"))
    ours.update(("files/" + f, f) for f in ("keep-start.sh", "common.sh"))      # for every start of the Solo
    for k, f in ours.items():
        files[k] = Path("package/drone", f).read_bytes().replace(b"\r\n", b"\n")
    for k, v in files.items():
        if b"PRIVATE KEY-----" in v and not k.endswith((".py", ".js", ".html")):
            sys.exit("refusing to pack a key: " + k)
    day = git("log", "-1", "--format=%cd", "--date=format:%Y%m%d", ref).decode().strip()
    # our own files count too: a changed installer is another version
    tools = hashlib.md5(b"".join(files[k] for k in sorted(ours))).hexdigest()[:3]
    version = "%s-%s-%s-%s" % (json.loads(files["files/version.json"])["version"], day, sha, tools)
    files["VERSION"] = (version + "\n").encode()
    files["MANIFEST.md5"] = "".join("%s  %s\n" % (hashlib.md5(v).hexdigest(), k) for k, v in sorted(files.items())).encode()

    OUT.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(OUT / "site", ignore_errors=True)
    for k, v in site.items():
        (OUT / "site" / k).parent.mkdir(parents=True, exist_ok=True)
        (OUT / "site" / k).write_bytes(v)
    tgz = OUT / "solo-drone.tar.gz"
    with tarfile.open(tgz, "w:gz", format=tarfile.GNU_FORMAT) as tar:
        for k in sorted(files):
            ti = tarfile.TarInfo("solo-drone/" + k)
            ti.size, ti.mtime = len(files[k]), int(stamp)
            ti.mode = 0o755 if k.endswith((".sh", ".py")) else 0o644
            tar.addfile(ti, io.BytesIO(files[k]))
    (OUT / "solo-drone.version").write_bytes((version + "\n").encode())
    (OUT / "solo-drone.md5").write_bytes((hashlib.md5(tgz.read_bytes()).hexdigest() + "\n").encode())
    print("%s  %s  %d files, %d KB" % (tgz.as_posix(), version, len(files), tgz.stat().st_size // 1024))
    print("%s  %d files, %d KB" % ((OUT / "site").as_posix(), len(site), sum(map(len, site.values())) // 1024))


if __name__ == "__main__":
    main()