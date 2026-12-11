#!/usr/bin/env python3
# make-setup-mac.py   (a Mac with Python 3, PyInstaller, paramiko and Pillow; run from the repo root)
# Builds build/out/mac/Solo-NG-Setup-Mac.dmg: "Solo-NG Setup.app" with everything inside, the same
# window and steps as the Windows Solo-NG-Setup.exe. Its contents come from Solo-NG-payload.zip,
# which make-setup-exe.py --bundle writes on the PC that builds the exe, or exe-to-payload.py takes
# out of a released Solo-NG-Setup.exe (packages, Open Solo images,
# Solo Web Utility), so both setups install exactly the same thing.
#
#   python3 scripts/host/make-setup-mac.py Solo-NG-payload.zip [--universal2] [--sign "Developer ID Application: ..."]
#       --sign: signs every part with the hardened runtime, ready for notarization (the workflow
#       notarizes the .dmg with notarytool and staples it)
#   python3 scripts/host/make-setup-mac.py --demo SoloWebUtility-folder demo.zip
#       a pretend payload (empty images with matching checksums), only to try the build itself
#
# Normally run by .github/workflows/mac-setup.yml on a GitHub macOS runner.
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

NAME = "Solo-NG Setup"
DMG = "Solo-NG-Setup-Mac"
OUT = Path("build/out/mac").resolve()
WORK = OUT / "work"
README = """Solo-NG Setup for macOS

1. Drag "Solo-NG Setup" to Applications (or just open it from here).
2. Open it. The first time, macOS says it "cannot verify" the app, because it is not signed
   by Apple yet. Click Done (not Move to Bin), then open System Settings > Privacy & Security,
   scroll down to "Solo-NG Setup was blocked", click Open Anyway and confirm with your password.
   On macOS 14 and older you can also right-click the app, choose Open, then Open again.
3. Allow it to find devices on your local network when macOS asks: that is the controller.

Then follow the window: props off, Solo and controller on, click Install. The Mac joins the
controller's SoloLink Wi-Fi by itself. If it can't, pick SoloLink_... in the Wi-Fi menu at the
top right of the screen and the setup goes on by itself.

Source and help: https://github.com/JBB2068/solo-ng
"""


ENTITLEMENTS = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>com.apple.security.cs.allow-unsigned-executable-memory</key><true/>
<key>com.apple.security.cs.disable-library-validation</key><true/>
</dict></plist>
"""


def sign(app, identity):
    """Inside out: every Mach-O file, then the app. Hardened runtime and a secure timestamp, as notarization wants."""
    ent = WORK / "entitlements.plist"
    ent.write_text(ENTITLEMENTS)
    cmd = ["codesign", "--force", "--timestamp", "--options", "runtime", "--entitlements", str(ent), "-s", identity]
    parts = []
    for f in app.rglob("*"):
        if f.is_file() and not f.is_symlink():
            with open(f, "rb") as h:
                magic = h.read(4)
            if magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
                parts.append(f)
    parts.sort(key=lambda f: len(f.parts), reverse=True)
    for f in parts:
        subprocess.run(cmd + [str(f)], check=True, capture_output=True)
    subprocess.run(cmd + [str(app)], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app)], check=True)
    print("signed %d parts and the app" % len(parts))


def icon(path):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))      # assets/brand/solo-ng-mark.svg
    ImageDraw.Draw(im).polygon([(64, 64), (960, 64), (64, 960)], fill="#70D800")
    im.save(path)


def demo(util, out):
    """A payload with the real layout and empty contents: the build and its self-test run, nothing installs."""
    util = Path(util).resolve()
    sys.path.insert(0, str(util))
    import deploy_to_drone

    def tgz(name):
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w:gz") as t:
            data = b"demo\n"
            i = tarfile.TarInfo(name + "/VERSION")
            i.size = len(data)
            t.addfile(i, io.BytesIO(data))
        return b.getvalue()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("payload/VERSION", "demo\n")
        z.writestr("payload/controller.tar.gz", tgz("solo-ng-controller"))
        z.writestr("payload/solo.tar.gz", tgz("solo-ng-solo"))
        for n in ("cube-info.py", "full_install.py", "update-opensolo.sh"):
            z.writestr("payload/" + n, "# demo\n")
        for n in ("3dr-solo.tar.gz", "3dr-controller.tar.gz"):
            data = b"demo " + n.encode()
            z.writestr("firmware/" + n, data)
            z.writestr("firmware/%s.md5" % n, "%s  %s\n" % (hashlib.md5(data).hexdigest(), n))
        for n in ("arducopter_CubeSolo_demo.apj", "arducopter_CubeGreen_demo.apj"):
            z.writestr("firmware/" + n, "{}")
        for rel, _ in deploy_to_drone.build_app_file_list("/x"):
            src = util / rel
            if src.is_file():
                z.write(src, rel)
            else:
                z.writestr(rel, "")
        z.write(util / "deploy_to_drone.py", "py/deploy_to_drone.py")
    print("demo payload", out)


def main():
    if sys.argv[1:2] == ["--demo"]:
        return demo(sys.argv[2], sys.argv[3])
    zpath = Path(sys.argv[1]).resolve()
    arch = "universal2" if "--universal2" in sys.argv else None
    identity = sys.argv[sys.argv.index("--sign") + 1] if "--sign" in sys.argv else None
    sys.dont_write_bytecode = True
    shutil.rmtree(OUT, ignore_errors=True)
    files = WORK / "files"
    files.mkdir(parents=True)
    with zipfile.ZipFile(zpath) as z:
        for n in z.namelist():
            if n.startswith("/") or ".." in Path(n).parts:
                sys.exit("bad name in the payload: " + n)
        z.extractall(files)
    version = (files / "payload" / "VERSION").read_text().strip()
    icns = WORK / "solo-ng.icns"
    icon(icns)

    datas = []
    for e in sorted(files.iterdir()):
        if e.name == "py":
            continue
        datas.append((str(e), e.name) if e.is_dir() else (str(e), "."))
    short = version.split("-")[0] if version[:1].isdigit() else "0.1"
    plist = {
        "CFBundleShortVersionString": short,
        "CFBundleVersion": version,
        "CFBundleDisplayName": NAME,
        "LSMinimumSystemVersion": "11.0",
        "NSHighResolutionCapable": True,
        "NSLocalNetworkUsageDescription": "Solo-NG Setup connects to your 3DR Solo controller and Solo over their Wi-Fi.",
        "NSHumanReadableCopyright": "GPL-3.0, https://github.com/JBB2068/solo-ng",
    }
    spec = WORK / "solo-ng-setup.spec"
    spec.write_text("""# written by make-setup-mac.py
a = Analysis([%r], pathex=[%r, %r], datas=%r, hiddenimports=["paramiko", "deploy_to_drone"],
             excludes=["bake_into_firmware", "unittest", "pydoc", "test", "PIL", "numpy"])
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name=%r, console=False, upx=False,
          target_arch=%r, argv_emulation=False)
coll = COLLECT(exe, a.binaries, a.datas, name=%r, upx=False)
app = BUNDLE(coll, name=%r, icon=%r, bundle_identifier="com.open-solo.solo-ng-setup", info_plist=%r)
""" % (str(Path("installer/setup_app.py").resolve()), str(Path("installer").resolve()), str(files / "py"),
       datas, NAME, arch, NAME, NAME + ".app", str(icns), plist), encoding="utf-8")
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
                    "--distpath", str(WORK / "dist"), "--workpath", str(WORK / "build"), str(spec)], check=True)
    app = WORK / "dist" / (NAME + ".app")
    if identity:
        sign(app, identity)

    res = WORK / "selftest.txt"
    r = subprocess.run([str(app / "Contents" / "MacOS" / NAME), "--selftest", str(res)], timeout=300)
    print(res.read_text() if res.exists() else "no answer from the app")
    if r.returncode:
        sys.exit("the app failed its own check")

    stage = WORK / "dmg"
    stage.mkdir()
    subprocess.run(["ditto", str(app), str(stage / app.name)], check=True)
    os.symlink("/Applications", stage / "Applications")
    (stage / "Read me first.txt").write_text(README)
    dmg = OUT / (DMG + ".dmg")
    subprocess.run(["hdiutil", "create", "-volname", NAME, "-srcfolder", str(stage), "-ov", "-format", "UDZO",
                    str(dmg)], check=True)
    if identity:
        subprocess.run(["codesign", "--force", "--timestamp", "-s", identity, str(dmg)], check=True)
    print("%s  %s  %.0f MB  sha256 %s" % (dmg, version, dmg.stat().st_size / 1e6,
                                          hashlib.sha256(dmg.read_bytes()).hexdigest()))


if __name__ == "__main__":
    main()
