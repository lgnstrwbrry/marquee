#!/usr/bin/env bash
# Install Marquee on Raspberry Pi OS (Bookworm or newer) as a systemd service.
# Run from the repository root:  sudo ./deploy/install-pi.sh
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "run with sudo"; exit 1; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"

apt-get update
apt-get install -y python3-venv python3-pip bluez

id marquee &>/dev/null || useradd --system --home /var/lib/marquee --shell /usr/sbin/nologin marquee
usermod -aG bluetooth,dialout marquee || true

install -d -o marquee -g marquee /var/lib/marquee /var/lib/marquee/plugins
# The marquee user owns /etc/marquee so the web UI can save config.yaml.
install -d -m 750 -o marquee -g marquee /etc/marquee

python3 -m venv /opt/marquee/venv
/opt/marquee/venv/bin/pip install --upgrade pip
/opt/marquee/venv/bin/pip install "$SRC[all]"

if [[ ! -f /etc/marquee/config.yaml ]]; then
  install -m 640 -o marquee -g marquee "$SRC/config.example.yaml" /etc/marquee/config.yaml
  echo "Created /etc/marquee/config.yaml: edit it for your devices."
fi
if [[ ! -f /etc/marquee/marquee.env ]]; then
  install -m 640 -o root -g marquee "$SRC/.env.example" /etc/marquee/marquee.env
  echo "Created /etc/marquee/marquee.env: set your token and secrets."
fi

install -m 644 "$SRC/deploy/marquee.service" /etc/systemd/system/marquee.service
systemctl daemon-reload
systemctl enable marquee

echo
echo "Check the config:  sudo -u marquee env \$(grep -v '^#' /etc/marquee/marquee.env | xargs) \\"
echo "                     /opt/marquee/venv/bin/marquee --config /etc/marquee/config.yaml --check"
echo "Start:             sudo systemctl start marquee && journalctl -u marquee -f"
echo "Open:              http://$(hostname -I | awk '{print $1}'):8080"
