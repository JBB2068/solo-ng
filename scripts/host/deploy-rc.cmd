@echo off
rem Phase 4: copy the RC/MAVLink bridge to Artoo under /opt/solo-openipc/.
rem Run from the repo root on Windows:  scripts\host\deploy-rc.cmd
rem Only writes under /opt/solo-openipc/. openipc.conf on the device is NOT
rem overwritten (other scripts may have tuned it): if it has no MAVLink section yet,
rem the section from the repo copy is appended (a .bak of the device file is kept).
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
%SSH% "mkdir -p /opt/solo-openipc/bin /opt/solo-openipc/etc" || exit /b 1
%SSH% "cat > /opt/solo-openipc/bin/rc_bridge.py && chmod 755 /opt/solo-openipc/bin/rc_bridge.py" < %T%\bin\rc_bridge.py || exit /b 1
%SSH% "cat > /opt/solo-openipc/start-rc.sh && chmod 755 /opt/solo-openipc/start-rc.sh" < %T%\start-rc.sh || exit /b 1
%SSH% "cat > /opt/solo-openipc/stop-rc.sh && chmod 755 /opt/solo-openipc/stop-rc.sh" < %T%\stop-rc.sh || exit /b 1
%SSH% "cat > /opt/solo-openipc/test-rc-bridge.sh && chmod 755 /opt/solo-openipc/test-rc-bridge.sh" < scripts\target\test-rc-bridge.sh || exit /b 1
%SSH% "cat > /tmp/openipc.conf.repo" < %T%\etc\openipc.conf || exit /b 1
%SSH% "C=/opt/solo-openipc/etc/openipc.conf; if grep -q '^MAV_RX_RADIO_PORT=' $C 2>/dev/null; then echo 'openipc.conf already has the MAVLink section'; elif [ -f $C ]; then cp $C $C.bak && sed -n '/^# MAVLink link/,/^BUTTON_LABEL_B=/p' /tmp/openipc.conf.repo > /tmp/mav.sect && printf '\n' >> $C && cat /tmp/mav.sect >> $C && echo 'appended MAVLink section (backup openipc.conf.bak)'; else cp /tmp/openipc.conf.repo $C && echo 'installed openipc.conf'; fi; rm -f /tmp/openipc.conf.repo /tmp/mav.sect"
%SSH% "cd /opt/solo-openipc && md5sum bin/rc_bridge.py start-rc.sh stop-rc.sh test-rc-bridge.sh"
