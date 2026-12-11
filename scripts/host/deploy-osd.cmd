@echo off
rem HDMI OSD: build and copy to Artoo (only under /opt/solo-openipc/). Run from the repo root:
rem   scripts\host\deploy-osd.cmd
rem Builds bin/hdmi_osd (the panel OSD, build/hdmi_osd) in WSL with arm-linux-gnueabihf-gcc,
rem then copies it with the classic osd.py and its fonts.
rem openipc.conf on the device is not overwritten; missing OSD lines are appended
rem (backup openipc.conf.bak-osd).
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
set T=target-root\opt\solo-openipc
wsl make -s -C build/hdmi_osd arm || exit /b 1
%SSH% "cat > /opt/solo-openipc/bin/hdmi_osd.new && chmod 755 /opt/solo-openipc/bin/hdmi_osd.new && mv /opt/solo-openipc/bin/hdmi_osd.new /opt/solo-openipc/bin/hdmi_osd" < build\hdmi_osd\hdmi_osd.arm || exit /b 1
for %%F in (osd.py osd_font_s.py osd_font_m.py osd_font_l.py rc_bridge.py) do (
  %SSH% "cat > /opt/solo-openipc/bin/%%F.new && chmod 755 /opt/solo-openipc/bin/%%F.new && mv /opt/solo-openipc/bin/%%F.new /opt/solo-openipc/bin/%%F" < %T%\bin\%%F || exit /b 1
)
for %%F in (start-video.sh stop-video.sh) do (
  %SSH% "cat > /opt/solo-openipc/%%F && chmod 755 /opt/solo-openipc/%%F" < %T%\%%F || exit /b 1
)
%SSH% "cat > /opt/solo-openipc/test-osd.sh && chmod 755 /opt/solo-openipc/test-osd.sh" < scripts\target\test-osd.sh || exit /b 1
%SSH% "C=/opt/solo-openipc/etc/openipc.conf; [ -e $C.bak-osd ] || cp $C $C.bak-osd; grep -q '^OSD=' $C || printf '\n# HDMI OSD (started by start-video.sh)\nOSD=1\nOSD_PORT=14650\nOSD_MARGIN=40\n' >> $C; for kv in OSD_STYLE=panels OSD_UNITS=metric OSD_DIST_UNIT= OSD_SPEED_UNIT= OSD_TEMP_UNIT= OSD_TEXT_SIZE=m OSD_BG=dark OSD_OPACITY=65 OSD_BG_OPACITY=50; do grep -q \"^${kv%%%%=*}=\" $C || echo \"$kv\" >> $C; done; grep '^OSD' $C"
%SSH% "cd /opt/solo-openipc && rm -f bin/osd_font.py bin/osd_font.pyc && python -c 'import py_compile; [py_compile.compile(f, doraise=True) for f in (\"bin/osd.py\", \"bin/osd_font_s.py\", \"bin/osd_font_m.py\", \"bin/osd_font_l.py\", \"bin/rc_bridge.py\")]' && sh -n start-video.sh && sh -n stop-video.sh && bin/hdmi_osd --help 2>&1 | head -n 1; md5sum bin/hdmi_osd bin/osd.py bin/osd_font_*.py bin/rc_bridge.py"
