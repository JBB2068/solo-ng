@echo off
rem Copies the camera firmware archives in build/out/camera-fw/ onto Artoo (/log/solo-openipc/camera-fw/)
rem for the over-the-air camera update on http://10.1.1.1/ . Keep the names: bin/camera_fw.py reads them.
cd /d "%~dp0..\.."
if not exist build\out\camera-fw\*-nor*.tgz (
    echo No camera firmware in build\out\camera-fw . See docs\camera-flash.md section 7.
    exit /b 1
)
ssh -F scripts/host/ssh_config artoo "mkdir -p /log/solo-openipc/camera-fw" || exit /b 1
for %%f in (build\out\camera-fw\*-nor*.tgz) do (
    scp -F scripts/host/ssh_config "%%f" artoo:/log/solo-openipc/camera-fw/ || exit /b 1
)
ssh -F scripts/host/ssh_config artoo "ls -l /log/solo-openipc/camera-fw"
