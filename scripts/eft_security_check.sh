#!/bin/bash
# Comprobaciones de seguridad desde Internet contra el sistema en AWS (EFT). Uso: scripts/eft_security_check.sh <IP> <API_KEY_CORE> <API_KEY_ANALYST>
# Escribe results/aws/security_check.txt. No imprime las claves.
HOST="${1:?ip}"; CORE="${2:?key core}"; ANALYST="${3:?key analyst}"
OUT="$(cd "$(dirname "$0")/.." && pwd)/results/aws/security_check.txt"
mkdir -p "$(dirname "$OUT")"
FIX="$(cd "$(dirname "$0")/.." && pwd)/tests/fixtures"
{
echo "Comprobación de seguridad desde Internet — $(date -u +%Y-%m-%dT%H:%M:%SZ) — objetivo $HOST"
echo
echo "## Puertos TCP (esperado: solo 80 y 443 abiertos)"
for p in 22 80 443 3000 5000 5001 5432 5672 6379 8080 9090 9100 15672 50051; do
  if nc -z -G 3 "$HOST" "$p" >/dev/null 2>&1; then echo "$p abierto"; else echo "$p cerrado"; fi
done
echo
echo "## Autenticación y autorización"
c() { curl -ks -o /dev/null -w '%{http_code}' "$@"; }
echo "POST /v1/score sin clave                -> $(c -H 'Content-Type: application/json' -d @"$FIX/legit.json" https://$HOST/v1/score) (esperado 401)"
echo "POST /v1/score con clave inválida       -> $(c -H 'X-API-Key: clave-invalida' -H 'Content-Type: application/json' -d @"$FIX/legit.json" https://$HOST/v1/score) (esperado 401)"
echo "POST /v1/score con clave core           -> $(c -H "X-API-Key: $CORE" -H 'Content-Type: application/json' -d @"$FIX/legit.json" https://$HOST/v1/score) (esperado 200)"
echo "GET /v1/cases con clave core (sin rol)  -> $(c -H "X-API-Key: $CORE" https://$HOST/v1/cases?status=pending) (esperado 403)"
echo "GET /v1/cases con clave analyst         -> $(c -H "X-API-Key: $ANALYST" https://$HOST/v1/cases?status=pending) (esperado 200)"
echo "POST /v1/admin/panic con clave analyst  -> $(c -X POST -H "X-API-Key: $ANALYST" -H 'Content-Type: application/json' -d '{"enabled":false}' https://$HOST/v1/admin/panic) (esperado 403)"
echo
echo "## Guardrail de PAN"
python3 - "$FIX/legit.json" <<'PY' > /tmp/pan_body.json
import json,sys
b=json.load(open(sys.argv[1])); b["card_token"]="4111111111111111"; print(json.dumps(b))
PY
echo "POST /v1/score con PAN válido (Luhn)    -> $(c -H "X-API-Key: $CORE" -H 'Content-Type: application/json' -d @/tmp/pan_body.json https://$HOST/v1/score) (esperado 422)"
rm -f /tmp/pan_body.json
echo
echo "## La respuesta no contiene el puntaje"
RESP=$(curl -ks -H "X-API-Key: $CORE" -H 'Content-Type: application/json' -d @"$FIX/legit.json" https://$HOST/v1/score)
echo "$RESP"
echo "$RESP" | grep -qi '"score"' && echo "FALLA: aparece score" || echo "OK: sin campo score"
echo
echo "## TLS y cabeceras"
curl -ksI https://$HOST/healthz | grep -iE "strict-transport|x-content-type|x-frame|referrer" 
for v in tls1_1 tls1_2 tls1_3; do
  out=$(echo | openssl s_client -connect "$HOST:443" -$v 2>&1)
  if echo "$out" | grep -q "Cipher is (NONE)\|alert protocol version\|handshake failure"; then
    echo "$v -> rechazado por el servidor"
  else
    echo "$v -> aceptado ($(echo "$out" | grep -E "^New, " | head -1))"
  fi
done
echo "(esperado: TLS 1.2 y 1.3 aceptados; TLS 1.1 rechazado)"
echo
echo "## Exposición de servicios internos por Nginx"
echo "GET /metrics   -> $(c https://$HOST/metrics) (esperado 404)"
echo "GET /          -> $(c https://$HOST/) (esperado 200: panel web)"
echo "GET /evidencia/escudo-deploy.log -> $(c https://$HOST/evidencia/escudo-deploy.log) (esperado 404: solo json, xml, png, txt)"
echo "GET /otra-ruta -> $(c https://$HOST/otra-ruta) (esperado 404)"
} > "$OUT" 2>&1
cat "$OUT"
