# CLAUDE.md — Escudo Digital (ITY1102 · EP3)

Sistema de detección de fraude en transacciones en tiempo real para el caso PagoSeguro. Es la **implementación** del diseño de las EP1/EP2 (arc42). Todo corre **en local con Docker Compose** (acordado con la docente en lugar de AWS). Grafana es la interfaz.

Idioma: código y comentarios en inglés; README, mensajes de commit y documentación en español.

> **EFT (evaluación final): este mismo sistema se despliega en AWS** (EC2 + Docker Compose, S3, SSM, GitHub Actions por OIDC, SageMaker). Esto reemplaza la regla de EP3 «no usar AWS». Región `us-east-2` (la política de la organización bloquea las demás) y EC2 `m7i-flex.large` (Free Plan). Infra en `infra/terraform`, despliegue en `infra/ec2/deploy.sh`, override `docker-compose.aws.yml`, pipeline `.github/workflows/ci-cd.yml`. Solo se implementa lo que pide la rúbrica del EFT.

## Reglas de trabajo (leer primero)

1. Trabaja **por fases** (sección "Fases"). No pases a la siguiente hasta que los criterios de aceptación de la actual pasen **ejecutándolos de verdad** (`docker compose ...`, `pytest`, `curl`). Si algo falla, corrige antes de seguir; no marques una fase como lista sin haber corrido su verificación.
2. **Un commit por fase** (`fase N: ...`). No commitear `data/`, `models/*.onnx|*.json` grandes, `.env`, certificados ni resultados pesados (ver `.gitignore`).
3. El dataset `data/creditcard.csv` (Kaggle mlg-ulb, ~150 MB) **lo descarga el usuario a mano**. Si no existe, detente y pídelo; no lo generes sintético.
4. Todo secreto/config por variables de entorno (`.env.example` versionado, `.env` ignorado). Las claves del repo son solo de demo.
5. Mantén los números del diseño EP2 como constantes en `app/config.py` (no los repartas por el código).
6. Al terminar cada fase, actualiza `README.md` (cómo levantar y verificar) y deja la evidencia reproducible en `results/`.
7. No inventes resultados: cualquier métrica que aparezca en el README debe salir de una ejecución real (`results/*.json|csv`).
8. Si una decisión no está en este archivo, elige la opción más simple que cumpla el criterio de aceptación y anótala en `docs/decisiones.md` (una línea).

## Constantes del diseño (fuente: EP2 + Caso 3)

| Constante | Valor |
|---|---|
| Umbrales de decisión | score < 0,3 → `approve` · 0,3–0,7 → `review` · > 0,7 → `block` |
| Timeout por llamada al modelo (gRPC) | 60 ms |
| Deadline global del circuit breaker | 180 ms |
| Lectura Redis | objetivo < 10 ms (EP2: 3 ms) |
| Presupuesto EP2 (p99) | 10 ms API + 3 ms Redis + 15 ms inferencia + 7 ms decisión/evento = 25 ms internos (+60 ms de red que no existe en local) |
| Metas de latencia a reportar | Caso: P99 < 90 ms (≤ 100 ms) · EP2: p99 < 200 ms |
| RabbitMQ | exchange `fraud.events` (topic), colas quorum, 3 entregas antes de DLQ |
| Alertas (EP2 §8.2) | p99 > 0,18 s por 5 min · fallback > 1 % · 5xx > 0,5 % · PSI > 0,2 · desviación de tasa de bloqueo > 50 % vs línea base 7 días |
| Reentrenamiento | PSI > 0,2 **y** ≥ 5.000 etiquetas nuevas **y** ≥ 24 h desde el último (en demo: variables de entorno que permiten reducirlos, p. ej. `RETRAIN_MIN_LABELS=500`, `RETRAIN_MIN_HOURS=0`) |
| Compuerta del candidato | mejor AUC-PR que el campeón · recall a 1 % FPR no empeora · p99 en sombra ≤ 15 ms |
| Canary | 10 % del tráfico; rollback si p99 > 180 ms o aumentan los errores |

Definiciones de negocio (usar exactamente estas en dashboards e informes):
- **Fraude efectivo** = fraudes con decisión `approve` / total de transacciones.
- **Falso positivo** = legítimas con decisión `block` / total de bloqueos (1 − precisión del bloqueo).

## Stack

Python 3.11 · FastAPI + uvicorn · grpcio / grpcio-tools / Protobuf · XGBoost (+ onnxruntime; ONNX opcional con prueba de paridad) · scikit-learn (IsolationForest, métricas) · SHAP · redis-py · aio-pika (RabbitMQ) · psycopg (PostgreSQL) · prometheus-client · MLflow · Locust · pytest · Nginx · Prometheus · Grafana. Una imagen base Python compartida (`docker/Dockerfile.python`) con `requirements.txt` por servicio.

## Estructura del repositorio

```
.
├── CLAUDE.md  README.md  docker-compose.yml  .env.example  .gitignore  Makefile
├── proto/fraude/v1/fraude.proto
├── data/                      # creditcard.csv (NO versionado)
├── models/                    # artefactos locales (ignorado salvo .gitkeep)
├── results/                   # métricas, curvas, reportes Locust (json/csv/png)
├── docs/decisiones.md
├── services/
│   ├── common/                # config, logging, métricas, features, esquemas de eventos
│   ├── trainer/               # entrenamiento, evaluación, SHAP, registro en MLflow
│   ├── model_service/         # servidor gRPC
│   ├── scoring_api/           # FastAPI
│   ├── workers/               # audit, feature_updater, case_service, notifier, anomaly
│   ├── drift_monitor/         # PSI, reentrenamiento, compuerta, canary, rollback
│   └── simulator/             # replay del dataset + Locust
├── infra/
│   ├── nginx/  postgres/init.sql  rabbitmq/definitions.json
│   ├── prometheus/prometheus.yml  prometheus/alerts.yml
│   └── grafana/provisioning/{datasources,dashboards,alerting}/  grafana/dashboards/*.json
└── tests/                     # pytest: unit + integración + resiliencia (los 15 TC)
```

## Contratos

### gRPC `fraude.v1` (proto/fraude/v1/fraude.proto)
Contrato de EP2 §7.5 (comparar con el documento y ajustar numeración de campos si difiere):
```proto
syntax = "proto3";
package fraude.v1;
service ModelInference { rpc Predict(ScoringRequest) returns (ScoringResponse); }
enum Channel { CHANNEL_UNSPECIFIED = 0; CHANNEL_POS = 1; CHANNEL_ECOMMERCE = 2; CHANNEL_ATM = 3; CHANNEL_APP = 4; }
message ScoringRequest {
  string transaction_id = 1;  string card_token = 2;  string customer_ref = 3;
  int64 amount_clp = 4;       Channel channel = 5;    string merchant_mcc = 6;
  int64 event_ts_ms = 7;      map<string, float> features = 8;
}
message ScoringResponse {
  string transaction_id = 1;  float score = 2;  string model_version = 3;  float inference_ms = 4;
}
```
`features` lleva `V1..V28` y `Amount` (valores del dataset). `amount_clp = round(Amount × 1000)` es una conversión de **simulación** (el dataset está en euros 2013); documentarlo en README.

### REST (FastAPI, prefijo `/v1`)
- `POST /v1/score` — entrada: `transaction_id`, `card_token`, `customer_ref`, `amount_clp`, `channel`, `merchant_mcc`, `event_ts_ms`, `features{V1..V28,Amount}`. Salida **solo**: `{"transaction_id","decision","mode"}` con `decision ∈ {approve,review,block}` y `mode ∈ {model,fallback}`. **Nunca** devolver `score`.
- `GET /v1/cases?status=pending` (rol analyst/supervisor) · `POST /v1/cases/{id}/verdict` (analyst propone; bloqueo definitivo requiere aprobación de un segundo usuario con rol supervisor).
- `POST /v1/admin/panic` `{ "enabled": true|false }` (rol supervisor) → flag en Redis (`flags:panic`) que fuerza modo reglas.
- `GET /healthz`, `GET /readyz` (comprueba Redis, RabbitMQ y gRPC), `GET /metrics`, `/docs` (Swagger).
- Auth: header `X-API-Key`; claves y roles por variables de entorno (`core`, `analyst`, `supervisor`). 401 si falta/errónea, 403 si el rol no alcanza.

### Guardrails de entrada (Pydantic + validadores)
- Rechazar con 422 cualquier string con un PAN válido (13–19 dígitos que pasen Luhn) en cualquier campo; no loguear ni persistir el payload rechazado.
- Tipos y rangos estrictos; tamaño máximo del cuerpo (Nginx y API); `transaction_id` idempotente.
- **Coherencia del modelo**: si el score es NaN, fuera de [0,1], o `model_version` no esperada → tratar como fallo y usar reglas.

### Fallback por reglas (determinista, sin modelo)
Con `Amount` y agregados de Redis (`sum_5m`, `cnt_5m` por `customer_ref`): `block` si `sum_5m` o `Amount` superan umbrales altos; `review` si `cnt_5m` alto o monto medio-alto; si no, `approve`. Umbrales en `config.py`. Se usa cuando: gRPC falla/expira (60 ms), deadline global (180 ms) vencido, breaker abierto, respuesta incoherente o `flags:panic` activo.

### Circuit breaker
Estados closed/open/half-open; abre tras N fallos consecutivos o ventana con tasa de error alta; half-open con sondas; expone `breaker_state` (0/1/2).

### Eventos RabbitMQ
Exchange `fraud.events` (topic), routing keys `transaccion.aprobada|revision|bloqueada`. Mensaje JSON: `event_id`, `transaction_id`, `customer_ref`, `card_token`, `decision`, `mode`, `score` (solo uso interno), `model_version`, `features` (JSON), `amount_clp`, `event_ts_ms`. Publisher confirms. Colas quorum por consumidor (`q.audit`, `q.features`, `q.cases`, `q.notify`, `q.anomaly`) con `x-delivery-limit: 3` y `x-dead-letter-exchange: fraud.dlx` → cola `q.dlq`. Consumidores con ack manual y operaciones idempotentes por `transaction_id`.

### PostgreSQL (infra/postgres/init.sql)
- `audit_log` **append-only**: trigger que rechaza `UPDATE`/`DELETE`/`TRUNCATE`. Campos: id, transaction_id (unique), decision, mode, model_version, score, features jsonb, created_at.
- `cases` (transaction_id unique, status, shap jsonb, created_at), `case_verdicts` (case_id, user, verdict, approver, created_at), `labels` (transaction_id, is_fraud, source, created_at).
- Rol de aplicación sin permisos de `UPDATE/DELETE` sobre `audit_log`.

### Redis (feature store online)
Por `customer_ref`: ZSET de eventos `(ts, amount)` con ventana de 5 min → `sum_5m`, `cnt_5m`; lectura vía pipeline. `flags:panic`. El Feature Updater actualiza desde `q.features`; la API lee (y puede actualizar en línea si el worker va atrasado). El dataset **no tiene id de cliente**: el simulador asigna `customer_ref` sintéticos (p. ej. 2.000 clientes) de forma determinista.

### Métricas Prometheus (nombres fijos; los dashboards dependen de ellos)
`scoring_request_duration_seconds` (histograma, label `mode`), `scoring_requests_total{decision,mode,status}`, `scoring_fallback_total{reason}`, `breaker_state`, `redis_lookup_duration_seconds`, `grpc_call_duration_seconds`, `model_inference_ms` (histograma en model-service), `model_active_version{version}`, `events_published_total`, `rabbitmq_*` (exporter oficial del plugin Prometheus), `feature_psi{feature}`, `drift_psi_max`, `block_rate_ratio_7d`, `canary_traffic_ratio`, `cases_pending`.

## Puertos

| Servicio | URL local |
|---|---|
| Gateway (HTTP / HTTPS autofirmado) | http://localhost:8080 · https://localhost:8443 |
| Swagger | http://localhost:8080/docs |
| Grafana (admin/admin demo) | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| MLflow | http://localhost:5000 |
| RabbitMQ management | http://localhost:15672 |
| PostgreSQL / Redis | solo red interna (opcional exponer 5432/6379 en dev) |

## Fases

Cada fase: **Hacer → Aceptación → Verificar**.

### Fase 0 — Esqueleto
- Hacer: estructura de carpetas, `.gitignore` (data/, models/, .env, certs, `__pycache__`), `.env.example`, `Makefile` (`up`, `down`, `train`, `test`, `load`, `logs`), `docker/Dockerfile.python`, `docker-compose.yml` con Redis, RabbitMQ, PostgreSQL, MLflow, Prometheus, Grafana (aún vacíos), `proto/` y generación de stubs (`make proto`).
- Aceptación: `docker compose up -d` deja todos *healthy*; existe `data/creditcard.csv` (si no, pedirlo al usuario).
- Verificar: `docker compose ps`; `python -c "import pandas as pd; df=pd.read_csv('data/creditcard.csv'); print(df.shape, df.Class.mean())"` → (284807, 31) y ≈ 0,00172.

### Fase 1 — Entrenamiento y evaluación
- Hacer (`services/trainer`): partición estratificada 70/15/15 con semilla fija; features `V1..V28, Amount` (Time se descarta; justificarlo en docs/decisiones.md); XGBoost con `scale_pos_weight`, early stopping en validación; métricas en test al umbral 0,7 y 0,3 (accuracy, precisión, recall, F1, AUC-PR, AUC-ROC, matriz de confusión, fraude efectivo y FP según definiciones); curva PR y matriz como PNG; SHAP summary; guardar `models/champion/` (modelo XGBoost JSON + ONNX si es válido con prueba de paridad ≤ 1e-4) y la distribución de referencia (deciles por feature) para PSI; registrar en MLflow (`fraude-xgb`, alias `champion`). Escribir también `results/test_split.parquet` (filas de prueba para el simulador).
- Aceptación: `results/metrics.json` completo; AUC-PR razonable (> 0,7 es lo esperable en este dataset; si es menor, investigar antes de seguir); modelo visible en MLflow.
- Verificar: `make train` (corre en contenedor, no al construir la imagen); abrir MLflow y revisar `results/metrics.json`.

### Fase 2 — Servicio de inferencia gRPC
- Hacer: servidor `ModelInference.Predict`, carga desde `models/champion/` (o MLflow), `model_version` en la respuesta, métrica `model_inference_ms`, health check gRPC, recarga en caliente al cambiar el alias `champion`; soporte de dos versiones (campeón/candidato) con enrutamiento por `hash(transaction_id) % 100 < canary_pct`.
- Aceptación: p99 de inferencia local ≤ 15 ms en 1.000 llamadas secuenciales; paridad de puntajes con el modelo entrenado.
- Verificar: script `scripts/bench_grpc.py` → `results/grpc_bench.json`.

### Fase 3 — Scoring API
- Hacer: endpoints, auth por rol, guardrails, lectura Redis, llamada gRPC con timeout 60 ms y deadline 180 ms, breaker, fallback, panic flag, decisión por umbrales, métricas; respuesta sin `score`. Publicación del evento (Fase 5 lo consume; aquí puede publicarse a RabbitMQ ya con confirms).
- Aceptación: TC-01…TC-09, TC-11 y TC-13 pasan (ver tests).
- Verificar: `curl -s -H "X-API-Key: $CORE_KEY" -H "Content-Type: application/json" -d @tests/fixtures/legit.json http://localhost:8080/v1/score` → `{"decision":"approve",...}` sin `score`; detener `model-service` y repetir → `mode":"fallback"`.

### Fase 4 — Gateway Nginx
- Hacer: TLS autofirmado (generar con script, no versionar), `limit_req` por clave, `client_max_body_size`, balanceo (`upstream`) entre réplicas de `scoring-api`, cabeceras de seguridad, proxy de `/docs`.
- Aceptación: funciona con `--scale scoring-api=4`; ráfaga sobre el límite devuelve 429.
- Verificar: `docker compose up -d --scale scoring-api=4`; `curl -k https://localhost:8443/healthz`; ráfaga con `hey`/`ab`/script.

### Fase 5 — Mensajería, workers y persistencia
- Hacer: topología RabbitMQ (`definitions.json`), workers: **audit** (inserta en `audit_log`), **feature_updater** (Redis), **case_service** (crea caso para `review`/`block`, calcula SHAP asíncrono con TreeExplainer, expone/persiste veredictos con doble aprobación), **notifier** (log/webhook simulado), **anomaly** (IsolationForest entrenado sobre train; marca anomalías). `init.sql` con trigger append-only.
- Aceptación: TC-03, TC-10, TC-12; tras 1.000 transacciones `audit_log` tiene 1.000 filas únicas; reentrega no duplica filas.
- Verificar: consulta SQL de conteo; publicar mensaje malformado y ver que cae en `q.dlq` tras 3 intentos; `UPDATE audit_log ...` falla.

### Fase 6 — Observabilidad
- Hacer: Prometheus (scrape de api, model-service, workers, RabbitMQ), `alerts.yml`, Grafana con **provisioning** de datasources (Prometheus + PostgreSQL) y 3 dashboards JSON: **Técnico**, **Modelo**, **Negocio** (ver contenido en el informe técnico §6) + reglas de alerta de EP2 §8.2. Nada manual: `docker compose up` debe dejar los tableros listos.
- Aceptación: los tres tableros cargan con datos bajo carga; las alertas se ven en Grafana → Alerting.
- Verificar: Fase 7 genera tráfico; revisar paneles; apagar `model-service` y esperar la alerta de fallback.

### Fase 7 — Simulador y carga
- Hacer: `services/simulator`: reproduce `results/test_split.parquet` a tasa configurable (`--tps`), con `--fraud-boost` (sobremuestreo de fraudes para la demo), `--drift` (desplaza medias de ~6 variables en k·σ) y escritura de etiquetas reales en `labels` (simula contracargos/veredictos). `locustfile.py` con tareas pesadas (score) y escenarios: nominal (2,3 TPS), alta (100), pico (1.000), degradado (modelo detenido). Guardar `results/locust_*.csv|html`.
- Aceptación: 5 min en estado estable por escenario; reporte de p50/p95/p99, TPS, % error, % fallback.
- Verificar: `make load SCENARIO=peak`; revisar `results/`.

### Fase 8 — Drift, reentrenamiento, canary y rollback
- Hacer (`services/drift_monitor`): PSI por feature (ventana reciente de `audit_log.features` vs referencia), publica `feature_psi`/`drift_psi_max`; si se cumplen las condiciones de reentrenamiento, entrena candidato (train original + muestras etiquetadas recientes), lo registra en MLflow, aplica la compuerta (AUC-PR, recall @ 1 % FPR, p99 en sombra), pide aprobación (`POST /v1/admin/promote` por supervisor; `AUTO_APPROVE=true` solo para demo), activa canary 10 % y vigila p99/errores; promueve a 100 % o revierte. Cada transición en `audit_log` o tabla `model_events`.
- Aceptación: TC-14 y TC-15: con `--drift` el PSI sube > 0,2 y salta la alerta; un candidato degradado (inyectable con `FORCE_BAD_CANDIDATE=true`) se revierte automáticamente.
- Verificar: logs del monitor + MLflow + panel "Modelo".

### Fase 9 — Pruebas (≥ 10; objetivo 15)
`pytest -v` sobre el sistema levantado (marca `integration`) + unitarios de guardrails/Luhn/breaker/umbrales. Mapa de casos: TC-01 legítima→approve · TC-02 fraude→block · TC-03 zona gris→review + caso · TC-04 API key inválida→401 · TC-05 PAN→422 · TC-06 NaN→fallback · TC-07 model-service caído→fallback + breaker · TC-08 latencia inyectada >60 ms→fallback ≤180 ms · TC-09 rate limit→429 · TC-10 mensaje venenoso→DLQ tras 3 intentos · TC-11 respuesta sin `score` · TC-12 auditoría inmutable · TC-13 panic→reglas · TC-14 drift→alerta · TC-15 canary degradado→rollback. Los resultados se guardan en `results/pytest_report.xml` (+ salida en consola para la captura).

### Fase 10 — Cierre
- Hacer: `README.md` (qué es, arquitectura, cómo descargar el dataset, `make up/train/test/load`, URLs, usuarios demo, limitaciones), `results/` con evidencia, script `scripts/collect_evidence.sh` que ejecute pruebas + carga y deje CSV/JSON listos para rellenar las tablas del informe técnico, `Dockerfile`s revisados (imágenes pequeñas, usuario no root, healthchecks).
- Aceptación: desde un clon limpio, siguiendo solo el README (+ dataset descargado), el sistema levanta y pasa `pytest`.
- Verificar: `git clone` en carpeta temporal + `make up train test`.

## Qué NO hacer
- No usar AWS ni servicios en la nube; no depender de internet en runtime (salvo `pip`/imágenes al construir).
- No entrenar durante `docker build`.
- No devolver el score al cliente; no guardar PAN; no hardcodear claves fuera de `.env.example`.
- No inflar resultados ni escribir métricas a mano en README o informes.
