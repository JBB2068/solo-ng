@echo off
rem Solo-NG branding: copy the HDMI splash and stage the STM32 firmware on Artoo
rem (only under /opt/solo-openipc/). Run from the repo root on Windows, after building
rem in WSL2 (scripts/host/make-splash.sh and make-artoo-splash.sh):
rem   scripts\host\deploy-brand.cmd
rem openipc.conf on the device is not overwritten: SPLASH and IDLE_TEXT are switched to
rem Solo-NG only if they still hold the old OpenIPC defaults (backup openipc.conf.bak-brand).
rem Then:
rem   scripts\host\deploy-osd.cmd and scripts\host\deploy-web.cmd  (Solo-NG text in the OSD, bridge, settings page)
rem   on Artoo: sh /opt/solo-openipc/install-boot-splash.sh        (HDMI boot screens; --undo for stock)
rem   on Artoo: sh /opt/solo-openipc/flash-artoo.sh solo-ng        (STM32 screen; only with Jon's go, then reboot)
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
set B=/opt/solo-openipc
%SSH% "mkdir -p %B%/share %B%/firmware" || exit /b 1
%SSH% "cat > %B%/share/solo-ng.fb.gz" < build\out\splash\solo-ng.fb.gz || exit /b 1
%SSH% "cat > %B%/firmware/artoo_4.0.0-solo-ng.bin" < build\out\artoo\artoo_4.0.0-solo-ng.bin || exit /b 1
%SSH% "cat > %B%/bin/psplash-openipc && chmod 755 %B%/bin/psplash-openipc" < %T%\bin\psplash-openipc || exit /b 1
for %%F in (install-boot-splash.sh flash-artoo.sh demo-idle-screen.sh) do (
  %SSH% "cat > %B%/%%F && chmod 755 %B%/%%F" < scripts\target\%%F || exit /b 1
)
%SSH% "C=%B%/etc/openipc.conf; [ -e $C.bak-brand ] || cp $C $C.bak-brand; sed -i -e 's|^SPLASH=%B%/share/openipc.fb.gz|SPLASH=%B%/share/solo-ng.fb.gz|' -e 's|^IDLE_TEXT=\"OpenIPC GS\"|IDLE_TEXT=\"Solo-NG GS\"|' $C; grep -E '^(SPLASH|IDLE_TEXT)=' $C"
%SSH% "cd %B% && sh -n bin/psplash-openipc && sh -n install-boot-splash.sh && sh -n flash-artoo.sh && md5sum share/solo-ng.fb.gz firmware/artoo_4.0.0-solo-ng.bin"
