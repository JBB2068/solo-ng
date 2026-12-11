@echo off
rem Stage the Solo-NG STM32 firmware 4.0.0-ng2 (controller screen: branding, full-screen
rem text page, vehicle battery voltage next to the satellite count; build/artoo-fw/) on
rem Artoo, under /opt/solo-openipc/firmware/ only, plus the updated flash-artoo.sh.
rem Nothing is flashed here. Run from the repo root on Windows, after building in WSL2
rem (build/artoo-fw/README.md, make-ng2.sh):
rem   scripts\host\deploy-artoo-fw.cmd
rem Then, only with Jon's go: on Artoo  sh /opt/solo-openipc/flash-artoo.sh ng2  and reboot.
rem Undo: sh /opt/solo-openipc/flash-artoo.sh ng1 (or solo-ng, stock) and reboot.
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set B=/opt/solo-openipc
%SSH% "mkdir -p %B%/firmware" || exit /b 1
%SSH% "cat > %B%/firmware/artoo_4.0.0-ng2.bin" < build\out\artoo_4.0.0-ng2.bin || exit /b 1
%SSH% "f=%B%/flash-artoo.sh; [ -e $f ] && [ ! -e $f.bak-ng2 ] && cp -p $f $f.bak-ng2; cat > $f.new && chmod 755 $f.new && mv $f.new $f" < scripts\target\flash-artoo.sh || exit /b 1
%SSH% "cd %B% && sh -n flash-artoo.sh && md5sum firmware/artoo_4.0.0-ng2.bin && ls firmware && cat /STM_VERSION"
