#!/usr/bin/env bash
# One-shot installer for VinylWallConfig on Raspberry Pi OS (Bookworm or newer).
#   curl -sSL https://raw.githubusercontent.com/P-Muench/VinylWallConfig/main/install.sh | sudo bash
# or, from a clone:  sudo ./install.sh
set -euo pipefail

REPO="${VWC_REPO:-https://github.com/P-Muench/VinylWallConfig.git}"
APP_DIR="${VWC_DIR:-/opt/VinylWallConfig}"
[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo $0"; exit 1; }

apt-get update
apt-get install -y git openssl python3 network-manager avahi-daemon ca-certificates curl

command -v docker >/dev/null || curl -sSL https://get.docker.com | sh
systemctl enable --now docker avahi-daemon

# Use the current checkout if run from one, otherwise clone.
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -f "$SRC/compose.yaml" ] && [ "$SRC" != "$APP_DIR" ]; then
  mkdir -p "$APP_DIR"; cp -a "$SRC/." "$APP_DIR/"
elif [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" pull --ff-only
elif [ ! -f "$APP_DIR/compose.yaml" ]; then
  git clone "$REPO" "$APP_DIR"
fi
cd "$APP_DIR"

# Reachable as <hostname>.local via mDNS (avahi). Default hostname: vinylwall.
hostnamectl set-hostname "${VWC_HOSTNAME:-vinylwall}"
sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t${VWC_HOSTNAME:-vinylwall}/" /etc/hosts
systemctl restart avahi-daemon
HOST="$(hostname)"
if [ ! -f certs/cert.pem ]; then
  mkdir -p certs
  openssl req -x509 -newkey rsa:4096 -keyout certs/key.pem -out certs/cert.pem \
    -days 3650 -nodes -subj "/CN=${HOST}.local" \
    -addext "subjectAltName=DNS:${HOST}.local,DNS:localhost"
fi

if [ ! -f .env ]; then
  cp .env.example .env
  sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -hex 32)|; \
          s|^DB_PASSWD=.*|DB_PASSWD=$(openssl rand -hex 12)|; \
          s|https://raspberrypi.local|https://${HOST}.local|g" .env
fi

# Captive portal: make the hotspot's DNS answer every name with the Pi itself.
mkdir -p /etc/NetworkManager/dnsmasq-shared.d
echo "address=/#/10.42.0.1" > /etc/NetworkManager/dnsmasq-shared.d/vwc-captive.conf

for u in vwc-wifi-setup vwc; do
  sed "s|@APP_DIR@|$APP_DIR|g" "deploy/$u.service" > "/etc/systemd/system/$u.service"
done
systemctl daemon-reload
systemctl enable vwc-wifi-setup.service vwc.service

echo
echo "Installed. Reboot to start (sudo reboot)."
echo "If the Pi has no network on boot it opens the Wi-Fi 'VinylWall-Setup' (password 'vinylwall');"
echo "join it from your phone and enter your Wi-Fi + Spotify credentials in the page that opens."
echo "Afterwards open https://${HOST}.local/"
