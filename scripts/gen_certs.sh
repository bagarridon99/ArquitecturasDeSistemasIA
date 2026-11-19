#!/bin/sh
# Self-signed TLS certificate for the local gateway (not versioned).
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)/infra/nginx/certs"
mkdir -p "$DIR"
if [ -f "$DIR/server.crt" ] && [ -f "$DIR/server.key" ]; then
  exit 0
fi
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
  -keyout "$DIR/server.key" -out "$DIR/server.crt" \
  -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" 2>/dev/null
chmod 644 "$DIR/server.key" "$DIR/server.crt"
echo "certificate written to $DIR"
