#!/usr/bin/env python3
# make-setup-exe.py   (Windows PC, Python 3 with PyInstaller and paramiko; run from the repo root)
# Builds build/out/setup/Solo-NG-Setup.exe: one file with everything inside (installer/, the two
# newest packages from make-package.py, Solo Web Utility with its Open Solo 4 images).
#
#   python scripts\host\make-package.py
#   python scripts\host\make-setup-exe.py [folder of SoloWebUtility2]
#   python scripts\host\make-setup-exe.py --files FOLDER     the files of an earlier setup (extract-payload.py)
#
# SoloWebUtility2 is only read. If its Solo image is older than its program, this stops: run its
# own release\build_exe.bat first.
import hashlib
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

NAME = "Solo-NG-Setup"
OUT = Path("build/out/setup").resolve()
WORK = OUT / "work"
CONTROLLER_MD5 = "5dc6ebaca3776cd4d23d5384861ac0ae"      # same as package/controller/update-opensolo.sh


def newest(which):
    found = sorted(Path("build/out/package").glob("solo-ng-%s-*.tar.gz" % which), key=lambda p: p.stat().st_mtime)
    if not found:
        sys.exit("no package for the %s: run python scripts\\host\\make-package.py" % which)
    with tarfile.open(found[-1]) as t:
        v = t.extractfile("solo-ng-%s/VERSION" % which).read().decode().strip()
        names = t.getnames()
    if "-dirty" in v:
        sys.exit("%s was built from uncommitted files: commit, then run make-package.py" % found[-1].name)
    if any(n.endswith(".key") for n in names):
        sys.exit("a radio key is in " + found[-1].name)
    return found[-1].resolve(), v


def icon(path):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (256, 256), (0, 0, 0, 0))      # assets/brand/solo-ng-mark.svg
    ImageDraw.Draw(im).polygon([(8, 8), (248, 8), (8, 248)], fill="#70D800")
    im.save(path, sizes=[(16, 16), (32, 32), (48, 48), (256, 256)])


def collect():
    """Everything that gets installed, as normal files in one folder."""
    util = Path(sys.argv[1] if len(sys.argv) > 1 else Path.home() / "Documents/SoloWebUtility2").resolve()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(util))
    import bake_into_firmware
    import deploy_to_drone
    if bake_into_firmware.is_firmware_stale()[0]:
        sys.exit("Solo Web Utility's Solo image is older than its program: run its release\\build_exe.bat first")
    ctrl, v1 = newest("controller")
    solo, v2 = newest("solo")
    if v1 != v2:
        sys.exit("the two packages are not from the same build: %s, %s" % (v1, v2))

    (WORK / "payload").mkdir(parents=True, exist_ok=True)
    pay = WORK / "payload"
    (pay / "VERSION").write_text(v1 + "\n")
    icon(pay / "solo-ng.ico")
    for src, name in ((ctrl, "controller.tar.gz"), (solo, "solo.tar.gz"),
                      (Path("scripts/target/cube-info.py"), "cube-info.py"),
                      (Path("installer/full_install.py"), "full_install.py"),
                      (Path("package/controller/update-opensolo.sh"), "update-opensolo.sh")):
        data = src.read_bytes()
        if not name.endswith(".gz"):
            data = data.replace(b"\r\n", b"\n")
        (pay / name).write_bytes(data)

    datas = [(str(p), "payload") for p in sorted(pay.iterdir())]
    # Exactly what Solo Web Utility's own installer uploads, and nothing that lies around there.
    for rel, _ in deploy_to_drone.build_app_file_list("/x"):
        datas.append((str(util / rel), str(Path(rel).parent)))
    fw = util / "firmware"
    files = [fw / n for n in ("3dr-solo.tar.gz", "3dr-solo.tar.gz.md5", "3dr-controller.tar.gz",
                              "3dr-controller.tar.gz.md5", "Solo.param", "SoloGreen.param", "solocustombuild.yaml")]
    for d in (".", "previous", "protected"):
        files += sorted((fw / d).glob("arducopter_Cube*.apj"))
    for f in files:
        datas.append((str(f), str(Path("firmware") / f.parent.relative_to(fw))))
    missing = [s for s, _ in datas if not Path(s).is_file()]
    if missing:
        sys.exit("missing:\n  " + "\n  ".join(missing))
    if hashlib.md5((fw / "3dr-controller.tar.gz").read_bytes()).hexdigest() != CONTROLLER_MD5:
        sys.exit("the controller image is not the one update-opensolo.sh knows")

    files = WORK / "files"
    if files.exists():
        shutil.rmtree(files)
    for src, d in datas:
        (files / d).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, files / d / Path(src).name)
    shutil.copyfile(util / "deploy_to_drone.py", files / "deploy_to_drone.py")
    return files


def main():
    sys.path.insert(0, "installer")
    import pack
    if sys.argv[1:2] == ["--files"]:
        files = Path(sys.argv[2]).resolve()
        WORK.mkdir(parents=True, exist_ok=True)
    else:
        files = collect()
    pack.make(str(files))
    # deploy_to_drone.py gets compiled in, and MD5SUMS is for the Mac and the phone
    datas = [(str(f), str(f.parent.relative_to(files))) for f in sorted(files.rglob("*"))
             if f.is_file() and f.name != "MD5SUMS" and f != files / "deploy_to_drone.py"]
    util, pay = files, files / "payload"

    spec = WORK / (NAME + ".spec")
    spec.write_text("""# written by make-setup-exe.py
a = Analysis([%r], pathex=[%r, %r], datas=%r, hiddenimports=["paramiko", "deploy_to_drone"],
             excludes=["bake_into_firmware", "unittest", "pydoc", "test", "PIL", "numpy"])
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, [], name=%r, console=False, upx=False, icon=%r)
""" % (str(Path("installer/setup_app.py").resolve()), str(Path("installer").resolve()), str(util), datas, NAME,
       str(pay / "solo-ng.ico")), encoding="utf-8")
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
                    "--distpath", str(OUT), "--workpath", str(WORK / "build"), str(spec)], check=True)
    exe = OUT / (NAME + ".exe")
    res = WORK / "selftest.txt"
    res.unlink(missing_ok=True)
    r = subprocess.run([str(exe), "--selftest", str(res)], timeout=300)
    print(res.read_text() if res.exists() else "no answer from the exe")
    if r.returncode:
        exe.unlink()
        sys.exit("the exe failed its own check")
    print("%s  %.0f MB  sha256 %s" % (exe, exe.stat().st_size / 1e6, hashlib.sha256(exe.read_bytes()).hexdigest()))


if __name__ == "__main__":
    main()
