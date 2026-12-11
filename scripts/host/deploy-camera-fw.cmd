@echo off
rem Pre-stage the cached OpenIPC camera firmware onto Artoo (/log/solo-openipc/camera-fw/)
rem so the setup screen at http://10.1.1.1/ can flash a camera over 5.8 GHz offline.
setlocal
set FW=build\out\camera-fw\openipc.ssc30kq-nor-wfbng.tgz
if not exist "%FW%" (
    echo Missing %FW%. Run:
    echo   powershell -ExecutionPolicy Bypass -File scripts\host\flash-camera.ps1 -Step prepare
    exit /b 1
)
ssh -F scripts/host/ssh_config artoo "mkdir -p /log/solo-openipc/camera-fw" || exit /b 1
scp -F scripts/host/ssh_config "%FW%" artoo:/log/solo-openipc/camera-fw/openipc.ssc30kq-nor-wfbng.tgz || exit /b 1
echo Staged %FW% on artoo:/log/solo-openipc/camera-fw/
