@echo off
rem Copy the Solo / Solo-NG switch files to the controller (only under /opt/solo-openipc/).
rem Run from the repo root on Windows:  scripts\host\deploy-switch.cmd
rem Then, on the controller:  sh /opt/solo-openipc/install-boot-default.sh --switch ; reboot
rem (edits /etc/inittab and rc.local, backups /etc/*.solo-openipc.bak; see docs/solo-ng-switch.md).
rem openipc.conf on the device is not overwritten: missing switch keys are appended
rem (backup openipc.conf.bak-switch).
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
for %%F in (bin/rc_bridge.py bin/mode_watch.py bin/osd.py bin/osd_font_s.py bin/osd_font_m.py bin/osd_font_l.py lib.sh solo-ng-mode.sh boot.sh start-video.sh stop-video.sh) do (
  echo %%F
  %SSH% "cat > /opt/solo-openipc/%%F.new && chmod 755 /opt/solo-openipc/%%F.new && mv /opt/solo-openipc/%%F.new /opt/solo-openipc/%%F" < %T%\%%F || exit /b 1
)
echo install-boot-default.sh
%SSH% "cat > /opt/solo-openipc/install-boot-default.sh && chmod 755 /opt/solo-openipc/install-boot-default.sh" < scripts\target\install-boot-default.sh || exit /b 1
%SSH% "C=/opt/solo-openipc/etc/openipc.conf; [ -e $C.bak-switch ] || cp $C $C.bak-switch; grep -q '^SOLO_CTL_PORT=' $C || printf '\n# Solo / Solo-NG switch (solo-ng-mode.sh)\nSOLO_CTL_PORT=5710\n' >> $C; grep -q '^SWITCH_FALLBACK_S=' $C || printf 'SWITCH_FALLBACK_S=45\n' >> $C; grep -q '^INJECT_RATE=' $C || printf 'INJECT_RATE=\"\"\n' >> $C; grep -E '^(BOOT_MODE|SOLO_CTL_PORT|SWITCH_FALLBACK_S|INJECT_RATE|CHANNEL)=' $C"
%SSH% "cd /opt/solo-openipc && python -m py_compile bin/rc_bridge.py bin/mode_watch.py bin/osd.py && rm -f bin/*.pyc && sh -n solo-ng-mode.sh && sh -n boot.sh && sh -n start-video.sh && sh -n stop-video.sh && sh -n install-boot-default.sh && echo install OK"
