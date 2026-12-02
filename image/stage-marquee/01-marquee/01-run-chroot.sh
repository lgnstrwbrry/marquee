#!/bin/bash -e
# Runs inside the image: service account, app venv, services.
id marquee >/dev/null 2>&1 || useradd --system --home-dir /var/lib/marquee --shell /usr/sbin/nologin marquee
usermod -aG bluetooth,systemd-journal marquee

install -d -o marquee -g marquee -m 750 /var/lib/marquee /var/lib/marquee/updates /var/lib/marquee/plugins
[ -f /var/lib/marquee/config.yaml ] || install -o marquee -g marquee -m 640 /tmp/marquee-install/config.yaml /var/lib/marquee/config.yaml

WHEEL=$(ls /tmp/marquee-install/marquee-*-py3-none-any.whl | head -n1)
VER=$(basename "$WHEEL" | sed -E 's/^marquee-([^-]+)-.*/\1/')
python3 -m venv "/opt/marquee/versions/${VER}/venv"
"/opt/marquee/versions/${VER}/venv/bin/pip" install --no-cache-dir --upgrade pip
"/opt/marquee/versions/${VER}/venv/bin/pip" install --no-cache-dir "${WHEEL}[all]"
ln -sfn "/opt/marquee/versions/${VER}" /opt/marquee/current
rm -rf /tmp/marquee-install

# Disable the first-boot user-rename wizard prompt path and keep SSH off by default
# (enable it from Settings > System with an SSH key).
systemctl disable ssh 2>/dev/null || true
# SSH is key-only however it gets enabled (Settings, or Raspberry Pi Imager at flash time).
# 10- sorts before cloud-init's 50-cloud-init.conf, and sshd keeps the first value it reads.
install -d -m 755 /etc/ssh/sshd_config.d
cat > /etc/ssh/sshd_config.d/10-marquee.conf <<'SSHD'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers admin
SSHD
chmod 644 /etc/ssh/sshd_config.d/10-marquee.conf
systemctl enable NetworkManager avahi-daemon bluetooth
systemctl enable marquee.service marquee-system.socket marquee-hotspot.service
