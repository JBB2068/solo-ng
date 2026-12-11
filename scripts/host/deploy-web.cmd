@echo off
rem Phase 6: copy the phone settings page and settings mode to Artoo (only under /opt/solo-openipc/).
rem Run from the repo root on Windows:  scripts\host\deploy-web.cmd
rem Then restart: reboot, or on Artoo: sh /opt/solo-openipc/web/restart-web.sh
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
%SSH% "mkdir -p /opt/solo-openipc/web /opt/solo-openipc/keys" || exit /b 1
for %%F in (lib.sh boot.sh settings-mode.sh start-rc.sh stop-rc.sh) do (
  %SSH% "cat > /opt/solo-openipc/%%F && chmod 755 /opt/solo-openipc/%%F" < %T%\%%F || exit /b 1
)
%SSH% "cat > /opt/solo-openipc/bin/rc_bridge.py && chmod 755 /opt/solo-openipc/bin/rc_bridge.py" < %T%\bin\rc_bridge.py || exit /b 1
%SSH% "cat > /opt/solo-openipc/web/settings_server.py && chmod 755 /opt/solo-openipc/web/settings_server.py" < %T%\web\settings_server.py || exit /b 1
%SSH% "cat > /opt/solo-openipc/web/index.html" < %T%\web\index.html || exit /b 1
%SSH% "cat > /opt/solo-openipc/web/restart-web.sh && chmod 755 /opt/solo-openipc/web/restart-web.sh" < %T%\web\restart-web.sh || exit /b 1
%SSH% "cd /opt/solo-openipc && python -c 'import py_compile; py_compile.compile(\"bin/rc_bridge.py\", doraise=True); py_compile.compile(\"web/settings_server.py\", doraise=True)' && for f in lib.sh boot.sh settings-mode.sh start-rc.sh stop-rc.sh web/restart-web.sh; do sh -n $f || echo BAD $f; done && md5sum bin/rc_bridge.py web/settings_server.py web/index.html settings-mode.sh"
