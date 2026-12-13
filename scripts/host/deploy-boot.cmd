@echo off
rem Copy the boot-default files to Artoo (only under /opt/solo-openipc/).
rem Run from the repo root on Windows:  scripts\host\deploy-boot.cmd
rem Then, on Artoo:  sh /opt/solo-openipc/install-boot-default.sh   (edits /etc, see the script)
rem openipc.conf on the device is not overwritten: a missing IDLE_SLEEP_MIN
rem line is appended (backup openipc.conf.bak-boot).
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
%SSH% "cat > /opt/solo-openipc/bin/rc_bridge.py && chmod 755 /opt/solo-openipc/bin/rc_bridge.py" < %T%\bin\rc_bridge.py || exit /b 1
%SSH% "cat > /opt/solo-openipc/boot.sh && chmod 755 /opt/solo-openipc/boot.sh" < %T%\boot.sh || exit /b 1
%SSH% "cat > /opt/solo-openipc/install-boot-default.sh && chmod 755 /opt/solo-openipc/install-boot-default.sh" < scripts\target\install-boot-default.sh || exit /b 1
%SSH% "C=/opt/solo-openipc/etc/openipc.conf; [ -e $C.bak-boot ] || cp $C $C.bak-boot; grep -q '^IDLE_SLEEP_MIN=' $C || printf '\n# Idle sleep: minutes with no vehicle/button/stick before the idle screen stops (0 = never)\nIDLE_SLEEP_MIN=10\n' >> $C; grep -E '^IDLE_SLEEP_MIN=' $C"
%SSH% "cd /opt/solo-openipc && python -c 'import py_compile; py_compile.compile(\"bin/rc_bridge.py\", doraise=True)' && sh -n boot.sh && sh -n install-boot-default.sh && md5sum bin/rc_bridge.py boot.sh install-boot-default.sh"
