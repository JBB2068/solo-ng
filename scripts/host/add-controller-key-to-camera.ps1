# Let the Solo-NG controller log in to an OpenIPC camera (Eachine Sphere Link), so the HDMI
# menu's camera page can read and change its settings over the WFB-NG tunnel.
# Needs config\keys\controller-camera.pub (written by scripts\host\deploy-menu.cmd) and the PC on
# the camera's LAN, where the PC's own key (~/.ssh/artoo_rsa) or the root password logs in.
#   powershell -ExecutionPolicy Bypass -File scripts\host\add-controller-key-to-camera.ps1 192.168.1.10
# Undo on the camera: delete the "solo-ng-controller" line from /root/.ssh/authorized_keys and
# /etc/dropbear/authorized_keys.
param([string]$Ip = "192.168.1.10")

$pub = "config\keys\controller-camera.pub"
if (-not (Test-Path $pub)) { Write-Error "$pub missing: run scripts\host\deploy-menu.cmd first"; exit 1 }
$key = (Get-Content $pub | Where-Object { $_ -match '^ssh-' } | Select-Object -First 1)
if (-not $key) { Write-Error "$pub has no public key line"; exit 1 }

$remote = @'
k=$(tr -d '\r\357\273\277')
for d in /root/.ssh /etc/dropbear; do
    mkdir -p $d
    grep -qF "$k" $d/authorized_keys 2>/dev/null || echo "$k" >> $d/authorized_keys
    chmod 600 $d/authorized_keys
done
chmod 700 /root/.ssh
chmod go-w /root
grep -c solo-ng-controller /root/.ssh/authorized_keys /etc/dropbear/authorized_keys
echo key-installed
'@ -replace "`r", ""

$key | ssh -i "$env:USERPROFILE\.ssh\artoo_rsa" -o StrictHostKeyChecking=accept-new "root@$Ip" $remote
