#!/bin/sh
# Self-signed TLS certificate for the gateway (not versioned).
# CERT_EXTRA_SAN adds more subjectAltName entries (the AWS deploy passes "IP:<public ip>").
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)/infra/nginx/certs"
mkdir -p "$DIR"
if [ -f "$DIR/server.crt" ] && [ -f "$DIR/server.key" ]; then
  exit 0
fi
SAN="DNS:localhost,IP:127.0.0.1"
[ -n "$CERT_EXTRA_SAN" ] && SAN="$SAN,$CERT_EXTRA_SAN"
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
  -keyout "$DIR/server.key" -out "$DIR/server.crt" \
  -subj "/CN=localhost" -addext "subjectAltName=$SAN" 2>/dev/null
chmod 644 "$DIR/server.key" "$DIR/server.crt"
echo "certificate written to $DIR"
