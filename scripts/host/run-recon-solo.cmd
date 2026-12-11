@echo off
rem Read-only recon of the Solo drone (10.1.1.10) using the project SSH config.
rem Nothing is written to the Solo. Output: recon\solo-recon.txt
cd /d "%~dp0\..\.."
if not exist recon mkdir recon
ssh -F scripts/host/ssh_config solo "sh -s" < scripts\host\recon-solo.sh > recon\solo-recon.txt
echo Recon finished with exit code %ERRORLEVEL%. Output: recon\solo-recon.txt
