@echo off
rem HDMI settings menu (docs/hdmi-menu.md): copy to Artoo (only under /opt/solo-openipc/).
rem Run from the repo root on Windows:  scripts\host\deploy-menu.cmd
rem Builds bin/hdmi_osd in WSL (it draws the menu), copies menu.py, rc_bridge.py, the
rem settings server (its whitelist is reused) and start-rc.sh / stop-rc.sh. Replaced
rem files are kept as *.bak-menu. Missing MENU_* keys are appended to the device's
rem openipc.conf. Then switch to Solo-NG again (or reboot) so the bridge and menu restart.
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
wsl make -s -C build/hdmi_osd arm || exit /b 1
%SSH% "cd /opt/solo-openipc && for f in bin/hdmi_osd bin/menu.py bin/rc_bridge.py web/settings_server.py start-rc.sh stop-rc.sh; do [ -e $f ] && [ ! -e $f.bak-menu ] && cp $f $f.bak-menu; done; true" || exit /b 1
%SSH% "cat > /opt/solo-openipc/bin/hdmi_osd.new && chmod 755 /opt/solo-openipc/bin/hdmi_osd.new && mv /opt/solo-openipc/bin/hdmi_osd.new /opt/solo-openipc/bin/hdmi_osd" < build\hdmi_osd\hdmi_osd.arm || exit /b 1
rem Camera page (docs/camera-settings.md): the SSH client (build/build-dropbear.sh) and bin/camera.py.
if not exist build\out\bin\dropbearmulti (echo build\out\bin\dropbearmulti missing: run  wsl sh build/build-dropbear.sh & exit /b 1)
%SSH% "cat > /opt/solo-openipc/bin/dropbearmulti.new && chmod 755 /opt/solo-openipc/bin/dropbearmulti.new && mv /opt/solo-openipc/bin/dropbearmulti.new /opt/solo-openipc/bin/dropbearmulti" < build\out\bin\dropbearmulti || exit /b 1
for %%F in (bin/menu.py bin/camera.py bin/calib.py bin/rc_bridge.py bin/fec_ctl.py web/settings_server.py web/index.html start-rc.sh stop-rc.sh) do (
  echo %%F
  %SSH% "cat > /opt/solo-openipc/%%F.new && chmod 755 /opt/solo-openipc/%%F.new && mv /opt/solo-openipc/%%F.new /opt/solo-openipc/%%F" < %T%\%%F || exit /b 1
)
%SSH% "C=/opt/solo-openipc/etc/openipc.conf; grep -q '^MENU=' $C || printf '\n# HDMI settings menu (docs/hdmi-menu.md)\nMENU=1\nMENU_BUTTON=preset1\nMENU_IDLE_S=120\nMENU_INVERT_Y=0\nMENU_PORT=14670\nMENU_CTL_PORT=14671\nMENU_MAV_PORT=14672\n' >> $C; grep '^MENU' $C"
rem 2026-12-14: stick rate 50 -> 100 Hz (an old default 50 only).
%SSH% "sed -i 's/^RC_RATE_HZ=50\([^0-9]\|$\)/RC_RATE_HZ=100\1/' /opt/solo-openipc/etc/openipc.conf; grep '^RC_RATE_HZ' /opt/solo-openipc/etc/openipc.conf"
%SSH% "cd /opt/solo-openipc && python -c 'import py_compile; [py_compile.compile(f, doraise=True) for f in (\"bin/menu.py\", \"bin/camera.py\", \"bin/calib.py\", \"bin/rc_bridge.py\", \"bin/fec_ctl.py\", \"web/settings_server.py\")]' && rm -f bin/*.pyc web/*.pyc && sh -n start-rc.sh && sh -n stop-rc.sh && python bin/menu.py --dump main && md5sum bin/hdmi_osd bin/menu.py bin/camera.py bin/calib.py bin/dropbearmulti bin/rc_bridge.py web/settings_server.py && echo install OK" || exit /b 1
rem The controller's camera key (made once). Its public half goes to the camera with
rem scripts\host\add-controller-key-to-camera.ps1.
if not exist config\keys mkdir config\keys
%SSH% "python /opt/solo-openipc/bin/camera.py --key" > config\keys\controller-camera.pub || exit /b 1
echo controller camera key:
type config\keys\controller-camera.pub
echo Restart the settings page too:  ssh artoo sh /opt/solo-openipc/web/restart-web.sh
echo Camera key, PC on the camera's LAN:  powershell -ExecutionPolicy Bypass -File scripts\host\add-controller-key-to-camera.ps1 192.168.1.10
