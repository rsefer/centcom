#!/bin/sh
# Installs Docker, Compose and Tailscale on a fresh host. provision-host.sh does the rest.

set -eu

if [ "$#" -gt 0 ]; then
  echo "Usage: $0" >&2
  exit 1
fi

sudo apt-get update

if ! command -v docker > /dev/null 2>&1; then
  for pkg in docker.io docker-doc docker-compose podman-docker containerd runc; do sudo apt-get -y remove "$pkg" || true; done

  # Add Docker's official GPG key:
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc

  # Add the repository to Apt sources:
  echo \
    "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian \
    $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
    sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
  sudo apt-get update

  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

sudo systemctl enable --now containerd.service docker.service

if ! getent group docker > /dev/null; then
  sudo groupadd docker
fi
if ! id -nG "$USER" | grep -qw docker; then
  sudo usermod -a -G docker "$USER"
fi

if ! docker compose version > /dev/null 2>&1; then
  echo "Docker Compose is not available; install the Docker Compose plugin before continuing." >&2
  exit 1
fi
sudo docker info > /dev/null
if ! command -v tailscale > /dev/null 2>&1; then
  sudo apt-get install -y ca-certificates curl
  installer="$(mktemp)"
  trap 'rm -f "$installer"' EXIT
  curl -fsSL https://tailscale.com/install.sh -o "$installer"
  sudo sh "$installer"
fi
echo "Bootstrap complete. Run 'sudo tailscale up --advertise-tags=tag:centcom --advertise-exit-node' to authenticate, then reconnect so Docker group membership takes effect."
