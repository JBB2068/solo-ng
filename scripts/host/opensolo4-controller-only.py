"""Controller-only Open Solo 4 install using SoloRevert's engine (solo_core).

SoloRevert's install_open_solo() needs the drone (preflight + copter first), so this calls its
primitives for the controller only. Arming differs from solo_core.stage_and_apply on purpose:
the controller runs 3DR 0.6.12, whose sololink_config ignores --reset and deletes RESETSETTINGS,
so we arm UPDATE + RESETSETTINGS directly (the same flags SoloWebUtility2's controller updater uses).
"""
import os, sys, tempfile, time
sys.path.insert(0, r"%USERPROFILE%\Documents\SoloRevert")
import solo_core as sc

p = sc.firmware_paths()
sc._require(p, "os_controller")
tmp = tempfile.mkdtemp(prefix="opensolo_ctrl_")
pkg = sc.extract_package(p["os_controller"], tmp)
tar, md5f = pkg["tar"], pkg["md5"]
expected = open(md5f).read().split()[0].lower()
actual = sc.file_md5(tar)
print("local md5", actual, "expected", expected)
assert actual == expected == "5dc6ebaca3776cd4d23d5384861ac0ae"

c = sc.connect(sc.CONTROLLER_IP, "Controller")
print("controller version:", sc.device_version(c))
sc.run(c, "sololink_config --update-prepare sololink")
name = os.path.basename(tar)
sc.upload(c, tar, f"{sc.UPDATE_DIR}/{name}")
sc.write_remote(c, f"{sc.UPDATE_DIR}/{name}.md5", f"{expected}  {name}\n")
sc.run(c, f"cd {sc.UPDATE_DIR} && md5sum -c {name}.md5")
sc.run(c, "ls -la /log/updates; df -k /log | tail -n 1")
# Same cleanup as sololink_config's update_apply_sololink, then arm with the reset flag kept.
sc.run(c, "rm -f /mnt/rootfs.rw/etc/inittab /mnt/rootfs.rw/*VERSION* /log/updates/FACTORYRESET "
          "/log/updates/UPDATEFAILED /log/updates/READY && "
          "touch /log/updates/UPDATE /log/updates/RESETSETTINGS && sync && "
          "[ -f /log/updates/UPDATE ] && [ -f /log/updates/RESETSETTINGS ] && echo ARMED_OK")
sc.run(c, "/usr/bin/updater_msg.py start", check=False)
print("rebooting controller...")
try:
    c.exec_command("sync; shutdown -r now", timeout=10)
    time.sleep(3)
except Exception:
    pass
c.close()
print("DONE: controller is rebooting and installing")
