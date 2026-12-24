#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID != 0 ]]; then
    echo "Run with sudo on the fresh Ubuntu VM." >&2
    exit 1
fi
# shellcheck source=/dev/null
source /etc/os-release
if [[ $ID != ubuntu || $VERSION_ID != 24.04 ]]; then
    echo "Ubuntu 24.04 is required." >&2
    exit 1
fi

apt-get update
apt-get install -y ca-certificates curl nginx openssl snapd
install -d -m 0755 /etc/apt/keyrings
key=$(mktemp)
trap 'rm -f -- "$key"' EXIT
curl --fail --silent --show-error --location --max-time 60 \
    https://download.docker.com/linux/ubuntu/gpg -o "$key"
install -m 0644 "$key" /etc/apt/keyrings/docker.asc
cat >/etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $VERSION_CODENAME
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
docker compose version

if ! snap list certbot >/dev/null 2>&1; then
    snap install --classic certbot
fi
/snap/bin/certbot --version
install -d -o root -g root -m 0700 /etc/tomato /var/backups/tomato
install -d -o root -g root -m 0755 /var/www/tomato-acme/.well-known/acme-challenge
