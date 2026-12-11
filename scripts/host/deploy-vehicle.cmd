@echo off
rem Copy the vehicle choice (3DR Solo / OpenIPC camera) files to the controller,
rem only under /opt/solo-openipc/ (docs/vehicle-choice.md). Run from the repo root:
rem   scripts\host\deploy-vehicle.cmd
rem Each replaced file is kept once as <file>.bak-vehicle. openipc.conf on the
rem device is not overwritten: missing VEHICLE / TUNNEL keys are appended
rem (backup openipc.conf.bak-vehicle). Restart the page: sh /opt/solo-openipc/web/restart-web.sh
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
for %%F in (lib.sh boot.sh solo-ng-mode.sh start-rc.sh stop-rc.sh bin/rc_bridge.py web/settings_server.py web/index.html) do (
  echo %%F
  %SSH% "f=/opt/solo-openipc/%%F; [ -e $f.bak-vehicle ] || cp -p $f $f.bak-vehicle; cat > $f.new && chmod 755 $f.new && mv $f.new $f" < %T%\%%F || exit /b 1
)
%SSH% "C=/opt/solo-openipc/etc/openipc.conf; [ -e $C.bak-vehicle ] || cp $C $C.bak-vehicle; grep -q '^VEHICLE=' $C || printf '\n# Vehicle: solo or camera (docs/vehicle-choice.md)\nVEHICLE=solo\n' >> $C; grep -q '^TUNNEL=' $C || printf 'TUNNEL=1\nTUN_ADDR=10.5.0.1/24\nTUN_TX_RADIO_PORT=160\nTUN_RX_RADIO_PORT=32\nTUN_UDP_IN=5800\nTUN_UDP_OUT=5801\n' >> $C; grep -E '^(BOOT_MODE|VEHICLE|TUNNEL|TUN_[A-Z_]+|CHANNEL)=' $C"
%SSH% "cd /opt/solo-openipc && python -c 'import py_compile; py_compile.compile(\"bin/rc_bridge.py\", doraise=True); py_compile.compile(\"web/settings_server.py\", doraise=True)' && rm -f bin/*.pyc web/*.pyc && for f in lib.sh boot.sh solo-ng-mode.sh start-rc.sh stop-rc.sh; do sh -n $f || echo BAD $f; done && echo deploy OK"
