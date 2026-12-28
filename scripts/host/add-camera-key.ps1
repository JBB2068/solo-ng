# Copy the PC's Artoo SSH public key (~/.ssh/artoo_rsa.pub) to an OpenIPC camera
# (e.g. the Eachine Sphere Link) so Claude can log in without the password.
# Asks for the camera's root password once (OpenIPC default 12345).
#   powershell -ExecutionPolicy Bypass -File scripts\host\add-camera-key.ps1 192.168.1.10
# Undo on the camera: rm /root/.ssh/authorized_keys /etc/dropbear/authorized_keys
param([string]$Ip = "192.168.1.10")

$remote = @'
k=$(cat)
for d in /root/.ssh /etc/dropbear; do
    mkdir -p $d
    grep -qF "$k" $d/authorized_keys 2>/dev/null || echo "$k" >> $d/authorized_keys
    chmod 600 $d/authorized_keys
done
chmod 700 /root/.ssh
chmod go-w /root
ls -ld /root /root/.ssh
wc -l /root/.ssh/authorized_keys /etc/dropbear/authorized_keys
echo key-installed
'@ -replace "`r", ""

Get-Content "$env:USERPROFILE\.ssh\artoo_rsa.pub" | ssh -o StrictHostKeyChecking=accept-new "root@$Ip" $remote
