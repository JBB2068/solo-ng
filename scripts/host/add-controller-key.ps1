# Let this PC log in to a 3DR Solo controller without a password, so that
# install-controller.ps1 works. Adds ~\.ssh\artoo_rsa.pub to the controller's
# /home/root/.ssh/authorized_keys; nothing else is changed. Asks once for the
# controller's root password.
#
#   powershell -ExecutionPolicy Bypass -File scripts\host\add-controller-key.ps1 -Ssid SoloLink_XXXXXX
#
#   -Device solo   the same for the Solo that is connected to that controller
#
# Undo: delete that line from /home/root/.ssh/authorized_keys on the controller.
param([Parameter(Mandatory = $true)][string]$Ssid, [ValidateSet('controller', 'solo')][string]$Device = 'controller')
$target = if ($Device -eq 'solo') { 'solo' } else { 'artoo' }
$known = "scripts/host/known_hosts_$Ssid" + $(if ($Device -eq 'solo') { '_solo' })
Set-Location (Join-Path $PSScriptRoot '..\..')      # ssh_config uses relative paths
if ($Ssid -notmatch '^SoloLink_[A-Za-z0-9_-]+$') { Write-Host "the Wi-Fi name looks wrong: $Ssid"; exit 1 }
function Get-Ssid { ((netsh wlan show interfaces) -match '^\s+SSID\s+:' | Select-Object -First 1) -replace '^\s+SSID\s+:\s*', '' }
for ($i = 0; $i -lt 4 -and (Get-Ssid) -ne $Ssid; $i++) { netsh wlan connect name=$Ssid | Out-Null; Start-Sleep 6 }
if ((Get-Ssid) -ne $Ssid) { Write-Host "STOP: this PC can't join $Ssid" -ForegroundColor Red; exit 1 }

# No double quotes in here: Windows PowerShell drops them.
$remote = @(
    'd=/home/root/.ssh; f=$d/authorized_keys; k=/tmp/pc-key.$$; umask 077',
    'tr -d ''\r\357\273\277'' > $k',
    'grep -q ''^ssh-rsa '' $k || { echo no key received; exit 1; }',
    'mkdir -p $d',
    'grep -qFf $k $f 2>/dev/null || { [ -s $f ] && echo >> $f; cat $k >> $f; }',
    'chmod 700 $d; chmod 600 $f; rm -f $k; sync; echo KEY ADDED'
) -join '; '
$o = @('-F', 'scripts/host/ssh_config', '-o', "UserKnownHostsFile=$known",
       '-o', 'StrictHostKeyChecking=accept-new')
Write-Host "Type the ${Device}'s root password (nothing shows while you type), then Enter:"
Get-Content "$env:USERPROFILE\.ssh\artoo_rsa.pub" |
    ssh @o -o PubkeyAuthentication=no -o NumberOfPasswordPrompts=3 $target $remote
if ($LASTEXITCODE -ne 0) { Write-Host "STOP: the key was not added" -ForegroundColor Red; exit 1 }
ssh @o -o BatchMode=yes $target "echo login without password works"
exit $LASTEXITCODE
