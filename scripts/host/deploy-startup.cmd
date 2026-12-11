@echo off
rem Power-on choice with four options (OpenIPC 5 GHz, WFB-NG 2.4 GHz, Stock SoloLink, Ask at
rem bootup; docs/vehicle-choice.md): copy the files to the controller, only under
rem /opt/solo-openipc/. Run from the repo root:   scripts\host\deploy-startup.cmd
rem Each replaced file is kept once as <file>.bak-startup. openipc.conf on the device is
rem not overwritten: missing CAMERA_CHANNEL / NG_BOOT_WAIT_S / ASK_TIMEOUT_S are appended
rem (backup openipc.conf.bak-startup). CAMERA_CHANNEL starts as the device's CHANNEL if
rem that is a 5 GHz channel, else 161. Then: sh /opt/solo-openipc/web/restart-web.sh
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
for %%F in (lib.sh boot.sh solo-ng-mode.sh start-video.sh bin/boot_ask.py bin/mode_watch.py bin/hdmi_banner.py bin/screen_page.py bin/rc_bridge.py bin/menu.py web/settings_server.py web/index.html) do (
  echo %%F
  %SSH% "f=/opt/solo-openipc/%%F; [ -e $f ] && [ ! -e $f.bak-startup ] && cp -p $f $f.bak-startup; cat > $f.new && chmod 755 $f.new && mv $f.new $f" < %T%\%%F || exit /b 1
)
%SSH% "C=/opt/solo-openipc/etc/openipc.conf; [ -e $C.bak-startup ] || cp $C $C.bak-startup; ch=$(sed -n 's/^CHANNEL=\([0-9]*\).*/\1/p' $C); [ ${ch:-1} -gt 14 ] && cc=$ch || cc=161; grep -q '^CAMERA_CHANNEL=' $C || printf '\n# Power-on choice (docs/vehicle-choice.md): the camera channel, CHANNEL is the Solo one\nCAMERA_CHANNEL=%%s\nNG_BOOT_WAIT_S=180\nASK_TIMEOUT_S=30\n' $cc >> $C; grep -E '^(BOOT_MODE|VEHICLE|CHANNEL|CAMERA_CHANNEL|NG_BOOT_WAIT_S|ASK_TIMEOUT_S)=' $C" || exit /b 1
%SSH% "cd /opt/solo-openipc && python -c 'import py_compile; [py_compile.compile(f, doraise=True) for f in (\"bin/boot_ask.py\", \"bin/mode_watch.py\", \"bin/hdmi_banner.py\", \"bin/screen_page.py\", \"bin/rc_bridge.py\", \"bin/menu.py\", \"web/settings_server.py\")]' && rm -f bin/*.pyc web/*.pyc && for f in lib.sh boot.sh solo-ng-mode.sh start-video.sh; do sh -n $f || echo BAD $f; done && python bin/menu.py --dump ctrl && echo deploy OK"
echo Restart the settings page too:  ssh artoo sh /opt/solo-openipc/web/restart-web.sh
