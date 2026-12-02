#!/bin/bash
# Despliegue en la EC2 (se ejecuta como root, por SSM desde el pipeline o a mano):
#   1) actualiza el código desde GitHub  2) renderiza .env desde SSM  3) baja el dataset de S3
#   4) levanta Docker Compose  5) entrena el primer modelo (solo la primera vez)
#   6) prueba de humo; si falla, vuelve a la versión anterior (rollback).
set -euo pipefail
exec > >(tee -a /var/log/escudo-deploy.log) 2>&1   # log persistente para diagnosticar (SSM trunca la salida)

REGION=us-east-2
APP_DIR=/opt/escudo-digital
cd "$APP_DIR"
export AWS_DEFAULT_REGION=$REGION
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.aws.yml"

PREVIOUS_SHA=$(git rev-parse HEAD)
git fetch --quiet origin main
git reset --hard origin/main
NEW_SHA=$(git rev-parse HEAD)
echo "deploy: ${PREVIOUS_SHA:0:7} -> ${NEW_SHA:0:7}"

# --- .env desde SSM Parameter Store (los valores nunca quedan en el repositorio)
param() { aws ssm get-parameter --name "/escudo/$1" --with-decryption --query Parameter.Value --output text; }
setv() { if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi; }
cp .env.example .env
setv POSTGRES_PASSWORD "$(param postgres_password)"
setv APP_DB_PASSWORD "$(param app_db_password)"
setv RO_DB_PASSWORD "$(param ro_db_password)"
setv RABBITMQ_DEFAULT_PASS "$(param rabbitmq_pass)"
setv GRAFANA_ADMIN_PASSWORD "$(param grafana_admin_password)"
setv API_KEY_CORE "$(param api_key_core)"
setv API_KEY_ANALYST "$(param api_key_analyst)"
setv API_KEY_SUPERVISOR "$(param api_key_supervisor)"
setv GATEWAY_HTTP_PORT 80
setv GATEWAY_HTTPS_PORT 443
chmod 600 .env

# --- IP pública (IMDSv2) para el certificado y la URL raíz de Grafana
TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
PUBLIC_IP=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/public-ipv4)
setv PUBLIC_HOST "$PUBLIC_IP"
CERT_EXTRA_SAN="IP:$PUBLIC_IP" sh scripts/gen_certs.sh

# --- dataset desde S3 (solo si falta)
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET="escudo-digital-$ACCOUNT"
mkdir -p data models results
# Los contenedores corren como uid 1000 (usuario app): models/ y results/ deben ser escribibles por él.
chown -R 1000:1000 models results
[ -f data/creditcard.csv ] || aws s3 cp "s3://$BUCKET/raw/creditcard.csv" data/creditcard.csv

# --- levantar la pila (sin --wait: en el primer despliegue model-service espera al primer modelo)
$COMPOSE up -d --build
# Nginx lee su configuración al arrancar y la plantilla es un archivo montado: se recrea para aplicar cambios.
$COMPOSE up -d --force-recreate --no-deps nginx

# --- primer modelo (el alias champion queda en la versión 1)
if [ ! -f models/.trained ]; then
  echo "entrenando el primer modelo..."
  $COMPOSE --profile tools run --rm --build trainer
  touch models/.trained
  $COMPOSE up -d
fi

rollback() {
  echo "SMOKE TEST FALLÓ: rollback a ${PREVIOUS_SHA:0:7}"
  git reset --hard "$PREVIOUS_SHA"
  $COMPOSE up -d --build
  exit 1
}

# --- prueba de humo: /readyz comprueba Redis, RabbitMQ y gRPC
for i in $(seq 1 60); do
  if curl -ksf https://127.0.0.1/readyz >/dev/null; then
    code=$(curl -ks -o /dev/null -w '%{http_code}' -X POST https://127.0.0.1/v1/score -H 'Content-Type: application/json' -d '{}')
    [ "$code" = "401" ] || rollback
    echo "OK: readyz 200 y /v1/score sin clave -> 401. Versión ${NEW_SHA:0:7} desplegada."
    exit 0
  fi
  sleep 5
done
rollback
