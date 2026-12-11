@echo off
rem Copy the cross-built wfb-ng binaries to Artoo under /opt/solo-openipc/bin/.
rem Run from the repo root on Windows:  scripts\host\deploy-bin.cmd
rem Only creates/overwrites files under /opt/solo-openipc/ (nothing stock is touched).
rem Uses "cat >" over ssh because Artoo's OpenSSH 6.2 has no sftp subsystem guarantee.
setlocal
set SSH=ssh -F scripts/host/ssh_config artoo
%SSH% "mkdir -p /opt/solo-openipc/bin" || exit /b 1
for %%B in (wfb_rx wfb_tx wfb_keygen wfb_tx_cmd) do (
  echo deploying %%B
  %SSH% "cat > /opt/solo-openipc/bin/%%B.new && chmod 755 /opt/solo-openipc/bin/%%B.new && mv /opt/solo-openipc/bin/%%B.new /opt/solo-openipc/bin/%%B" < build\out\bin\%%B || exit /b 1
)
%SSH% "cat > /opt/solo-openipc/test-wfb-mon24.sh" < scripts\target\test-wfb-mon24.sh || exit /b 1
rem Artoo has md5sum but no sha256sum; compare with build/out/bin/BUILDINFO.txt md5 lines.
%SSH% "cd /opt/solo-openipc/bin && md5sum wfb_rx wfb_tx wfb_keygen wfb_tx_cmd && ls -l"
