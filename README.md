# Escudo Digital (ITY1102 · EP3)

Sistema de detección de fraude en transacciones en tiempo real para el caso PagoSeguro. Implementa el diseño de las EP1/EP2 y corre en local con Docker Compose; Grafana es la interfaz. El detalle de contratos, constantes y fases está en [CLAUDE.md](CLAUDE.md).

Estado: **Fase 4 (gateway Nginx)**.

## Requisitos

- Docker Desktop abierto, con Compose v2 y al menos 6 GB de RAM asignados.
- El dataset **Credit Card Fraud Detection** (Kaggle, mlg-ulb): descargar, descomprimir y dejar el archivo en `data/creditcard.csv` (~150 MB). No se versiona.

## Cómo levantar

```bash
make up      # crea .env desde .env.example si falta y levanta todo hasta quedar healthy
make proto   # regenera los stubs gRPC en services/common/gen/
make down
```

## URLs locales

| Servicio | URL |
|---|---|
| Gateway HTTP / HTTPS (autofirmado) | http://localhost:8080 · https://localhost:8443 |
| Swagger | http://localhost:8080/docs |
| Grafana (admin/admin, demo) | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| MLflow | http://localhost:5001 |
| RabbitMQ management | http://localhost:15672 |
| PostgreSQL / Redis | solo red interna |

MLflow usa el 5001 en el host porque en macOS el 5000 lo ocupa AirPlay. Se cambia con `MLFLOW_PORT` en `.env`.

## Cómo verificar la Fase 0

```bash
docker compose ps    # los seis servicios en "healthy"
docker run --rm -v "$PWD/data:/data:ro" python:3.11-slim sh -c \
  "pip install -q pandas && python -c \"import pandas as pd; df=pd.read_csv('/data/creditcard.csv'); print(df.shape, df.Class.mean())\""
# esperado: (284807, 31) y ≈ 0.00172
```

## Fase 1: entrenamiento y evaluación

```bash
make train    # corre en contenedor; deja models/champion/, results/ y registra fraude-xgb en MLflow
```

Genera `results/metrics.json`, `results/pr_curve.png`, `results/confusion_matrix.png`, `results/shap_summary.png` y `results/test_split.parquet` (este último no se versiona; lo usa el simulador). El modelo queda registrado en MLflow como `fraude-xgb` con el alias `champion`.

Resultados de la última ejecución (conjunto de prueba, 42,722 filas y 74 fraudes; fuente: `results/metrics.json`):

| Métrica | Valor |
|---|---|
| AUC-PR | 0.8516 |
| AUC-ROC | 0.9776 |
| Recall a 1 % de falsos positivos | 0.8784 |
| Precisión / recall a umbral 0,7 | 0.9077 / 0.7973 |
| Precisión / recall a umbral 0,3 | 0.8551 / 0.7973 |
| Fraude efectivo (fraude aprobado / total) | 0.00035 |
| Falsos positivos (legítimas bloqueadas / bloqueos) | 0.0923 |

## Fase 2: servicio de inferencia gRPC

`model-service` implementa `ModelInference.Predict` (contrato `fraude.v1`). Carga el modelo del alias `champion` de MLflow (si MLflow no responde, usa `models/champion/`) y revisa cada 5 s si el alias cambió para recargarlo sin reiniciar. También carga el alias `candidate` y enruta a él `crc32(transaction_id) % 100 < canary_pct`, con `canary_pct` leído de Redis (`flags:canary_pct`). Expone `model_inference_ms` y `model_active_version` en el puerto 9100 y health check gRPC.

```bash
make up
docker compose --profile tools run --rm bench   # escribe results/grpc_bench.json
```

Resultado de la última ejecución (1.000 llamadas secuenciales; fuente: `results/grpc_bench.json`):

| Medida | Valor |
|---|---|
| p50 / p95 / p99 de inferencia | 0.132 / 0.158 / 0.196 ms |
| p99 ida y vuelta gRPC | 0.420 ms |
| Diferencia máxima de puntaje frente al modelo entrenado | 0.0 |

## Fase 3: Scoring API

`scoring-api` (FastAPI) expone `POST /v1/score` y responde solo `{transaction_id, decision, mode}`; nunca devuelve el puntaje. Flujo por transacción: una lectura a Redis (idempotencia, bandera de pánico y ventana de 5 min) → llamada gRPC al modelo (timeout 60 ms, deadline global 180 ms, circuit breaker) → decisión por umbrales (0,3 / 0,7) o por reglas si hubo fallo → evento a RabbitMQ con confirmación → actualización en línea de la ventana.

Reglas de fallback (`mode: fallback`) cuando: el modelo falla o expira, el breaker está abierto, la respuesta es incoherente (NaN, fuera de [0,1] o versión inesperada), las features son inválidas (NaN o fuera de rango) o el pánico está activo.

Autenticación por cabecera `X-API-Key` (claves por rol en `.env`): `core` puntúa; `supervisor` activa el pánico (`POST /v1/admin/panic`). Se responde 401 sin clave o con clave errónea y 403 si el rol no alcanza. Un string con un número de tarjeta válido (13–19 dígitos que pasan Luhn) en cualquier campo da 422, sin repetir ni guardar el contenido.

Las fixtures `tests/fixtures/{legit,fraud,gray}.json` salen de filas reales del conjunto de prueba (`scripts/make_fixtures.py`).

## Fase 4: gateway Nginx

Todo el tráfico entra por Nginx: HTTP en 8080 y HTTPS con certificado autofirmado en 8443 (`make up` lo genera con `scripts/gen_certs.sh`; no se versiona). Aplica un límite de tasa por clave (`NGINX_RATE_LIMIT_RPS`, por defecto 1.500 req/s con ráfaga de 200; 429 al excederlo), tamaño máximo de cuerpo de 16 KB, cabeceras de seguridad y balanceo entre las réplicas de `scoring-api`. `/metrics` no se expone por el gateway.

```bash
curl -k https://localhost:8443/healthz
curl -s -H "X-API-Key: core-demo-key" -H "Content-Type: application/json" \
  -d @tests/fixtures/legit.json http://localhost:8080/v1/score
docker compose up -d --scale scoring-api=4     # Nginx se reinicia solo y toma las nuevas réplicas
```
