@echo off
rem Install the WFB-NG air side on the Solo drone (10.1.1.10, via a stock controller's SoloLink).
rem Run from the repo root on Windows:  scripts\host\deploy-solo.cmd
rem Only creates/overwrites files under /opt/solo-openipc/ on the Solo; nothing stock is touched
rem and nothing is started. The Solo uses the same static binaries as the controller (build\out\bin)
rem and the drone half of the controller's key pair (config\keys\drone.key, never committed).
setlocal
set SSH=ssh -F scripts/host/ssh_config solo
set T=target-solo\opt\solo-openipc
if not exist config\keys\drone.key (echo config\keys\drone.key missing & exit /b 1)
%SSH% "mkdir -p /opt/solo-openipc/bin /opt/solo-openipc/etc /opt/solo-openipc/keys && chmod 700 /opt/solo-openipc/keys" || exit /b 1
for %%B in (wfb_rx wfb_tx wfb_keygen wfb_tx_cmd) do (
  echo bin/%%B
  %SSH% "cat > /opt/solo-openipc/bin/%%B.new && chmod 755 /opt/solo-openipc/bin/%%B.new && mv /opt/solo-openipc/bin/%%B.new /opt/solo-openipc/bin/%%B" < build\out\bin\%%B || exit /b 1
)
for %%F in (start-air.sh stop-air.sh status-air.sh uninstall-air.sh lib-air.sh air-boot.sh install-air-boot.sh bin/mav_serial.py bin/air_ctl.py bin/vid_stop.py bin/udpq_log.py) do (
  echo %%F
  %SSH% "cat > /opt/solo-openipc/%%F.new && chmod 755 /opt/solo-openipc/%%F.new && mv /opt/solo-openipc/%%F.new /opt/solo-openipc/%%F" < %T%\%%F || exit /b 1
)
rem Keep an edited air.conf on the Solo: install the new one as air.conf.new if one exists.
%SSH% "if [ -e /opt/solo-openipc/etc/air.conf ]; then cat > /opt/solo-openipc/etc/air.conf.new; echo 'etc/air.conf kept, new defaults in etc/air.conf.new'; else cat > /opt/solo-openipc/etc/air.conf; echo etc/air.conf; fi" < %T%\etc\air.conf || exit /b 1
rem An older kept air.conf: append the switch keys (bin/air_ctl.py) if missing.
%SSH% "C=/opt/solo-openipc/etc/air.conf; grep -q '^CTL_PORT=' $C || sed -n '/^# Solo \/ Solo-NG switch/,/^HOT_START_C=/p' $C.new >> $C; grep -E '^(CHANNEL|CTL_PORT|SWITCH_FALLBACK_S|HOT_STOP_C|HOT_START_C)=' $C" || exit /b 1
echo keys/drone.key
%SSH% "cat > /opt/solo-openipc/keys/drone.key && chmod 600 /opt/solo-openipc/keys/drone.key" < config\keys\drone.key || exit /b 1
%SSH% "cd /opt/solo-openipc && md5sum bin/wfb_* keys/drone.key && python -m py_compile bin/mav_serial.py bin/air_ctl.py bin/vid_stop.py bin/udpq_log.py && rm -f bin/*.pyc && echo install OK"
echo To start the switch listener at every boot (edits /etc/rc.local, backup kept):
echo   ssh into the Solo and run:  sh /opt/solo-openipc/install-air-boot.sh
