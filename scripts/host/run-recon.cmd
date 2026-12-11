@echo off
rem Runs the read-only Phase 1 recon on Artoo using the project SSH config (key auth).
rem Nothing is written to the controller. Output: recon\artoo-recon.txt
cd /d "%~dp0\..\.."
if not exist recon mkdir recon
ssh -F scripts/host/ssh_config artoo "sh -s" < scripts\host\recon-artoo.sh > recon\artoo-recon.txt
echo Recon finished with exit code %ERRORLEVEL%. Output: recon\artoo-recon.txt
