#!/usr/bin/env python3
# make-setup-mac.py FILES VERSION   (on a Mac with python.org's Python, PyInstaller, Pillow and
# paramiko as universal2; run from the repo root, normally by .github/workflows/installers.yml)
# Builds build/out/setup-mac/Solo-NG-Setup-Mac.zip: "Solo-NG Setup.app" for Intel and Apple
# chips with the same files as the Windows setup (FILES is extract-payload.py's folder).
# Not signed by Apple yet: the owner has to allow it once in System Settings.
import subprocess
import sys
from pathlib import Path

NAME = "Solo-NG Setup"
OUT = Path("build/out/setup-mac").resolve()


def archs(f):
    r = subprocess.run(["lipo", "-archs", str(f)], capture_output=True, text=True)
    return sorted(r.stdout.split()) if r.returncode == 0 else None


def main(files, version):
    from PIL import Image, ImageDraw
    work = OUT / "work"
    work.mkdir(parents=True)
    im = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((100, 100, 924, 924), 185, fill="#111310")
    d.polygon([(270, 270), (754, 270), (270, 754)], fill="#70D800")      # assets/brand/solo-ng-mark.svg
    im.save(work / "icon.icns")
    plist = {
        "CFBundleShortVersionString": version, "CFBundleVersion": version, "LSMinimumSystemVersion": "11.0",
        "NSHighResolutionCapable": True,
        "NSLocalNetworkUsageDescription": "Solo-NG Setup connects to your controller and your Solo over their Wi-Fi.",
    }
    spec = work / "mac.spec"
    spec.write_text("""# written by make-setup-mac.py
a = Analysis([%r], pathex=[%r], hiddenimports=["paramiko", "json", "base64", "hashlib"],
             excludes=["unittest", "pydoc", "test", "PIL", "numpy"])
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name=%r, console=False, upx=False,
          target_arch="universal2")
# One folder of plain files, so that nothing in it is taken for a part of the program.
files = Tree(%r, prefix="files")
app = BUNDLE(COLLECT(exe, a.binaries, a.datas, files, name=%r, upx=False), name=%r, icon=%r,
             bundle_identifier="com.open-solo.solo-ng-setup", info_plist=%r)
""" % (str(Path("installer/setup_app.py").resolve()), str(Path("installer").resolve()), NAME,
       str(Path(files).resolve()), NAME, NAME + ".app", str(work / "icon.icns"), plist), encoding="utf-8")
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
                    "--distpath", str(OUT), "--workpath", str(work / "build"), str(spec)], check=True)
    app = OUT / (NAME + ".app")
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    parts = [app / "Contents/MacOS" / NAME] + [f for f in app.rglob("*") if f.suffix in (".so", ".dylib")]
    one = ["%s: %s" % (f.name, archs(f)) for f in parts
           if "/files/" not in str(f) and archs(f) not in (None, ["arm64", "x86_64"])]
    if one or not archs(parts[0]):
        sys.exit("not for both kinds of Mac:\n  " + "\n  ".join(one))
    z = OUT / "Solo-NG-Setup-Mac.zip"
    subprocess.run(["ditto", "-c", "-k", "--keepParent", str(app), str(z)], check=True)
    print("%s  %.0f MB" % (z, z.stat().st_size / 1e6))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: make-setup-mac.py FILES VERSION")
    main(*sys.argv[1:])
