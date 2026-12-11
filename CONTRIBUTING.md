# Contributing

This repo is private. Ask Jon (JBB2068) to add you as a collaborator.

## Workflow

1. Never commit to `main` directly. Create a branch: `git switch -c your-name/short-topic`.
2. Push it and open a pull request against `main`.
3. Someone else reviews it; merge with "Squash and merge". The branch is deleted on merge.
4. Before starting new work: `git switch main` and `git pull`.

GitHub does not enforce this on a free account's private repo (branch protection needs GitHub Pro),
so please follow it by hand.

## Things that must never be committed

`.gitignore` already blocks these, but check `git status` before every commit:

- WFB-NG keys: `gs.key`, `drone.key`, anything under `config/keys/` or `target-root/opt/solo-openipc/keys/`.
  Each person generates or receives their own pair; never share them through git.
- SSH private keys (`~/.ssh/artoo_rsa` and similar) and any other `*.pem`, `*_rsa`, `.env` file.
- Controller config files with the Wi-Fi passphrase (`hostapd.conf`, `wpa_supplicant.conf`).
- Controller backups under `backup/` (only the README is tracked).
- When pasting command output into docs or `recon/`, redact passwords and passphrases
  (the recon scripts already do this for Wi-Fi passphrases).

## Working on the controller

See `CLAUDE.md` for the project rules (one phase at a time, back up before changing `/etc`,
install only under `/opt/solo-openipc/`) and `PROGRESS.md` for the current state. Log what you
changed on the device and how to undo it in `PROGRESS.md`.
