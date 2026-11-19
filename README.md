# Escudo Digital (ITY1102 · EP3)

Sistema de detección de fraude en transacciones en tiempo real para el caso PagoSeguro. Implementa el diseño de las EP1/EP2 y corre en local con Docker Compose; Grafana es la interfaz. El detalle de contratos, constantes y fases está en [CLAUDE.md](CLAUDE.md).

Estado: **Fase 8 (drift, reentrenamiento, canary y rollback)**.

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

## Fase 5: mensajería, workers y persistencia

Cada decisión se publica en el exchange `fraud.events` (topic) con la clave `transaccion.aprobada|revision|bloqueada`. La topología (colas quorum `q.audit`, `q.features`, `q.cases`, `q.notify`, `q.anomaly`, y `q.dlq` vía `fraud.dlx`) está en `infra/rabbitmq/definitions.json` y la importa el contenedor de un solo uso `rabbitmq-init`. Cada consumidor usa ack manual; un mensaje que falla se reintenta y al tercer intento pasa a `q.dlq`.

| Worker | Cola | Qué hace |
|---|---|---|
| `audit-worker` | `q.audit` | Inserta en `audit_log` (idempotente por `transaction_id`) |
| `feature-updater` | `q.features` | Actualiza la ventana de 5 min en Redis |
| `case-service` | `q.cases` | Crea el caso de `review`/`block` y calcula SHAP |
| `notifier` | `q.notify` | Webhook simulado (log) |
| `anomaly-worker` | `q.anomaly` | IsolationForest marca anomalías |

PostgreSQL (`infra/postgres/init.sql`): `audit_log` es append-only (un trigger rechaza UPDATE, DELETE y TRUNCATE para cualquier rol, y el rol de aplicación no tiene esos permisos), más `cases`, `case_verdicts`, `labels` y `model_events`.

Casos en la API (roles `analyst` y `supervisor`): `GET /v1/cases?status=pending` y `POST /v1/cases/{id}/verdict`. El analista cierra un caso legítimo o propone fraude; el bloqueo definitivo lo aprueba un supervisor (usuario distinto).

Verificación:

```bash
docker compose exec postgres psql -U fraude -d fraude -c "select count(*), count(distinct transaction_id) from audit_log"
docker compose exec -e PGPASSWORD=fraude_app_demo postgres psql -U fraude_app -d fraude -c "update audit_log set decision='approve'"   # permission denied
```

## Fase 6: observabilidad

Todo se aprovisiona por archivos; al hacer `make up` Grafana (http://localhost:3000, admin/admin) queda con:

- **Fuentes de datos**: Prometheus y PostgreSQL (este con un rol de solo lectura).
- **Tableros** (carpeta *Escudo Digital*): **Técnico** (TPS, latencia p50/p95/p99 de API, modelo, gRPC y Redis, 5xx, fallback, breaker, colas y DLQ), **Modelo** (versión activa, PSI por variable, canary, distribución de puntajes, anomalías y ciclo del modelo) y **Negocio** (aprobación/revisión/bloqueo, fraude efectivo, falsos positivos, casos pendientes y tiempo de resolución).
- **Alertas** (Grafana → Alerting, y las mismas reglas en `infra/prometheus/alerts.yml`): p99 > 0,18 s por 5 min, fallback > 1 %, 5xx > 0,5 %, PSI > 0,2 y desviación de la tasa de bloqueo > 50 % frente a la línea base de 7 días.

Prometheus scrapea cada réplica de `scoring-api` (por DNS), `model-service`, los cinco workers y RabbitMQ (plugin oficial, incluida la profundidad por cola).

Prueba de la alerta de fallback: con tráfico activo, `docker compose stop model-service`; en unos 80 s `FallbackAlto` pasa a *firing* tanto en Prometheus (http://localhost:9090/alerts) como en Grafana; al ejecutar `docker compose start model-service` se resuelve.

## Fase 7: simulador y carga

**Simulador** (`services/simulator`): reproduce `results/test_split.parquet` contra el gateway a una tasa configurable y escribe las etiquetas reales en `labels` (simula contracargos y veredictos). Como el dataset no trae id de cliente, asigna 2.000 clientes sintéticos de forma determinista. `amount_clp = round(Amount × 1000)` es una conversión de simulación (el dataset está en euros de 2013).

```bash
docker compose --profile tools run --rm simulator --tps 50 --duration 120 --fraud-boost 20 --drift 1.5
#   --fraud-boost k  sobremuestrea los fraudes k veces (para la demo)
#   --drift k        desplaza la media de V4, V10, V11, V12, V14 y V17 en k desviaciones estándar
```

**Carga con Locust** (`make load SCENARIO=nominal|high|peak|degraded`): cada escenario corre 60 s de calentamiento (descartados de las estadísticas) y 5 min de estado estable, con 4 réplicas de `scoring-api`; el degradado detiene `model-service` durante la prueba. Deja `results/locust_<escenario>.html`, los CSV y `results/locust_<escenario>_summary.json`.

Resultados (latencia medida en el cliente, incluyendo Nginx; fuente: `results/locust_*_summary.json`):

| Escenario | TPS obj. | TPS real | p50 (ms) | p95 (ms) | p99 (ms) | Error (%) | Fallback (%) |
|---|---|---|---|---|---|---|---|
| Nominal | 2.3 | 2.3 | 11 | 16 | 23 | 0 | 0 |
| Carga alta | 100 | 100.0 | 12 | 17 | 21 | 0 | 0 |
| Pico | 1000 | 947.9 | 24 | 140 | 200 | 0 | 21.626 |
| Degradado (reglas) | 100 | 100.0 | 11 | 15 | 19 | 0 | 100 |

Notas sobre estas mediciones:
- En el pico, Locust corre con 4 procesos y reporta los percentiles por encima de 100 ms aproximados a múltiplos de 10 ms. El generador de carga, Nginx, 4 réplicas de API, el modelo y los workers comparten las mismas CPU del portátil, así que el pico mide el sistema completo en una sola máquina, no un despliegue real.
- El 21,6 % de fallback del pico son llamadas al modelo que superan el timeout de 60 ms cuando la CPU se satura; la respuesta sigue siendo válida (decisión por reglas) y el error es 0 %. Con 100 TPS el fallback es 0 %.
- Locust muestra errores de `use_response_times_cache` al escribir el historial del pico; no afectan al resumen, pero `locust_peak_stats_history.csv` queda incompleto.

## Fase 8: drift, reentrenamiento, canary y rollback

`drift-monitor` calcula cada 15 s el PSI de las 29 variables (ventana reciente de `audit_log.features` frente a la distribución de referencia del campeón, deciles de entrenamiento) y publica `feature_psi{feature}`, `drift_psi_max`, `block_rate_ratio_7d` y `canary_traffic_ratio`. El ciclo, con cada transición en la tabla `model_events`:

1. **Reentrenamiento** cuando se cumplen a la vez PSI > 0,2, etiquetas nuevas suficientes y horas desde el último. Entrena con el conjunto de entrenamiento original más las muestras recientes con etiqueta real, y registra el candidato en MLflow (alias `candidate`).
2. **Compuerta**: AUC-PR mejor que el campeón, recall a 1 % de falsos positivos sin empeorar y p99 en sombra ≤ 15 ms, medidos sobre una parte de los datos recientes que no se usó para entrenar.
3. **Aprobación humana**: `POST /v1/admin/promote` con `{"approve": true|false}` (rol supervisor); con `AUTO_APPROVE=true` se aprueba sola (solo para demo).
4. **Canary** del 10 % del tráfico durante `CANARY_MINUTES`. Se revierte si el p99 supera 180 ms o si aumentan los errores (fallback + 5xx) más de 1 punto sobre la línea base.
5. **Promoción** del alias `champion` al candidato (el servicio de modelo lo recarga solo), o **rollback** que borra el alias candidato y devuelve el 100 % al campeón.

Valores de producción: 5.000 etiquetas, 24 h y aprobación manual. El `.env.example` trae los de demo (`RETRAIN_MIN_LABELS=500`, `RETRAIN_MIN_HOURS=0`, `AUTO_APPROVE=true`, canary de 2 min). Para probar el rollback: `FORCE_BAD_CANDIDATE=true` (o la bandera de Redis `flags:force_bad_candidate`) hace que el candidato degrade bajo tráfico real.

Demostración reproducible:

```bash
docker compose --profile tools run --rm simulator --tps 50 --duration 420 --fraud-boost 20 --drift 2
docker compose logs -f drift-monitor      # y el panel «Modelo» de Grafana
```

Resultado de una ejecución real (fuente: `results/drift_cycle_events.json`): con 2σ de drift el PSI máximo pasó de 0,013 (tráfico normal) a más de 5; el monitor reentrenó con 4,499 filas etiquetadas recientes, el candidato v2 pasó la compuerta (AUC-PR 0.987 frente a 0.956 del campeón en datos recientes), corrió en canary 2 min y fue promovido; como la demo no tiene enfriamiento, repitió el ciclo (v3 y v4 también promovidos; un v5 en canary se descartó a mano al terminar la demo, evento `manual_reset`) mientras el PSI frente a la referencia seguía alto.
