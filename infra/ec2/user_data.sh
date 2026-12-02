#!/bin/bash
# Arranque de la EC2 (Amazon Linux 2023): Docker, Compose, Buildx, swap y clon del repositorio.
# El despliegue en sí lo hace infra/ec2/deploy.sh (lo invoca el pipeline por SSM).
set -euxo pipefail

dnf install -y docker git
systemctl enable --now docker

# Compose v2 y Buildx como plugins de Docker (el Dockerfile usa RUN --mount, que exige BuildKit).
mkdir -p /usr/local/lib/docker/cli-plugins
curl -fsSL https://github.com/docker/compose/releases/download/v2.29.7/docker-compose-linux-x86_64 \
  -o /usr/local/lib/docker/cli-plugins/docker-compose
curl -fsSL https://github.com/docker/buildx/releases/download/v0.17.1/buildx-v0.17.1.linux-amd64 \
  -o /usr/local/lib/docker/cli-plugins/docker-buildx
chmod +x /usr/local/lib/docker/cli-plugins/docker-compose /usr/local/lib/docker/cli-plugins/docker-buildx

# 8 GB de RAM justos para toda la pila: 4 GB de swap como colchón.
if [ ! -f /swapfile ]; then
  dd if=/dev/zero of=/swapfile bs=1M count=4096
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

[ -d /opt/escudo-digital ] || git clone https://github.com/bagarridon99/ArquitecturasDeSistemasIA.git /opt/escudo-digital
touch /var/lib/cloud/instance/escudo-bootstrap-done
