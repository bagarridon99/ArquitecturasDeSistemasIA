# Escudo Digital (ITY1102 · EP3)

Sistema de detección de fraude en transacciones en tiempo real para el caso PagoSeguro. Es la implementación del diseño de las EP1/EP2 (arc42): una API recibe cada transacción, consulta un modelo de aprendizaje supervisado por gRPC y responde **solo la decisión** (`approve`, `review` o `block`); si el modelo falla, decide por reglas. Corre con **Docker Compose** en local (EP3) y, para la Evaluación Final Transversal (EFT), **desplegado en AWS** (ver [Despliegue en AWS](#despliegue-en-aws-eft)); **Grafana** es la interfaz. Contratos, constantes y fases están en [CLAUDE.md](CLAUDE.md); las decisiones que no estaban allí, en [docs/decisiones.md](docs/decisiones.md).

## Arquitectura

```
cliente ──► Nginx (TLS, límite de tasa) ──► scoring-api ×N ──gRPC──► model-service ◄── MLflow (alias champion/candidate)
                                              │   │                       ▲
                                              │   └── Redis (ventana 5 min, banderas, idempotencia)
                                              ▼
                                     RabbitMQ  fraud.events (topic, colas quorum, DLQ)
        ┌──────────┬───────────┬──────────┬──────────┐
     audit      features     cases      notify    anomaly   ──► PostgreSQL (audit_log append-only, cases, labels, model_events)
                                                    drift-monitor: PSI, reentrenamiento, compuerta, canary, rollback
Prometheus ◄── métricas de todos los servicios ──► Grafana (tableros Técnico, Modelo, Negocio + alertas)
```

## Despliegue en AWS (EFT)

El mismo sistema corre en una EC2 en `us-east-2` (cuenta del EFT). Solo se implementa lo que pide la rúbrica; las decisiones y sus causas están en [docs/decisiones.md](docs/decisiones.md) (bloque «EFT»).

| Qué | Dónde |
|---|---|
| Panel web | `https://<IP>/` (estado, probador de transacciones, casos, enlaces a Grafana y evidencia medida; la clave API se escribe en la página y no se guarda) |
| API y Swagger | `https://<IP>/docs` (certificado autofirmado: aceptar la excepción) · `POST https://<IP>/v1/score` con `X-API-Key` |
| Grafana | `https://<IP>/grafana/` (usuario `admin`; la clave está en SSM) |
| Puertos abiertos | solo 80 y 443; sin SSH (acceso por Session Manager); Prometheus, RabbitMQ y MLflow no se exponen |

La IP es la salida `public_ip` de Terraform (`terraform output public_ip`).

```bash
# Infraestructura (cuenta del EFT; allowed_account_ids impide aplicarlo en otra)
cd infra/terraform && AWS_PROFILE=escudo terraform init && AWS_PROFILE=escudo terraform apply
# Dataset a S3 (el CSV no se versiona)
aws s3 cp data/creditcard.csv s3://escudo-digital-<cuenta>/raw/ --profile escudo
# Despliegue: cada push a main ejecuta .github/workflows/ci-cd.yml (test → build → deploy → smoke test)
# Claves (se generan en Terraform y viven en SSM Parameter Store)
aws ssm get-parameter --name /escudo/api_key_core --with-decryption --query Parameter.Value --output text --profile escudo --region us-east-2
aws ssm get-parameter --name /escudo/grafana_admin_password --with-decryption --query Parameter.Value --output text --profile escudo --region us-east-2
# Entrenamiento y endpoint Serverless en SageMaker (borra el endpoint al terminar); deja results/aws/sagemaker_*.json
AWS_PROFILE=escudo python scripts/sagemaker_eft.py
```

**Operación y costos.** Apagar al terminar cada sesión: `aws ec2 stop-instances --instance-ids <id> --profile escudo --region us-east-2` (la IP elástica se conserva; prender con `start-instances`). Para borrar todo: `terraform destroy`. La evidencia medida en AWS (pruebas, carga, SageMaker, costos) está en `results/aws/`.

## Requisitos

- Docker Desktop abierto, con Compose v2 y al menos 6 GB de RAM asignados.
- El dataset **Credit Card Fraud Detection** (Kaggle, mlg-ulb): descargar, descomprimir y dejar el archivo en `data/creditcard.csv` (~150 MB). No se versiona.

## Cómo levantar y verificar

```bash
make up        # crea .env, genera el certificado TLS y levanta todo (en un clon nuevo, model-service y
               # anomaly-worker esperan al primer modelo y quedan healthy cuando termina make train)
make train     # entrena el modelo, lo registra en MLflow (alias champion) y escribe results/
make test      # 46 pruebas: unitarias + los 15 casos TC-01…TC-15 (results/pytest_report.xml)
make load SCENARIO=peak   # nominal | high | peak | degraded (results/locust_*)
make down
```

`make test` espera a que el sistema esté listo (hasta 5 min) y necesita el modelo entrenado, y **supone que el alias `champion` es la versión 1** (las fixtures de `tests/fixtures/` se calibraron con ella; un clon limpio con `make up train` ya lo cumple). `scripts/collect_evidence.sh` ejecuta pruebas y carga y deja `results/evidence_tables.json` y `results/evidence_load.csv` con los valores para las tablas del informe.

| Servicio | URL local |
|---|---|
| Gateway HTTP / HTTPS (autofirmado) | http://localhost:8080 · https://localhost:8443 |
| Swagger | http://localhost:8080/docs (carga sus archivos desde un CDN: necesita internet en el navegador) |
| Grafana | http://localhost:3000 (admin / admin) |
| Prometheus | http://localhost:9090 |
| MLflow | http://localhost:5001 (el 5000 lo ocupa AirPlay en macOS; se cambia con `MLFLOW_PORT`) |
| RabbitMQ | http://localhost:15672 (usuario y clave en `.env`) |
| PostgreSQL / Redis | solo red interna |

**Usuarios demo** (claves en `.env.example`, solo para uso local): `X-API-Key` con rol `core` (puntúa), `analyst` (casos) y `supervisor` (casos, pánico y promoción).

```bash
curl -s -H "X-API-Key: core-demo-key" -H "Content-Type: application/json" \
  -d @tests/fixtures/legit.json http://localhost:8080/v1/score
# {"transaction_id":"fixture-legit-0001","decision":"approve","mode":"model"}
```

## Qué hace cada pieza

- **scoring-api** (FastAPI, varias réplicas): `POST /v1/score` (nunca devuelve el puntaje), casos `GET /v1/cases` y `POST /v1/cases/{id}/verdict` (el bloqueo definitivo lo aprueba un segundo usuario, supervisor), pánico `POST /v1/admin/panic`, promoción `POST /v1/admin/promote`, `/healthz`, `/readyz`, `/metrics`. Guardrails: rechaza con 422 cualquier campo con un número de tarjeta válido (Luhn) sin repetirlo ni registrarlo; features NaN o fuera de rango se deciden por reglas.
- **Resiliencia**: timeout de 60 ms por llamada al modelo, deadline global de 180 ms, circuit breaker y fallback por reglas (`mode: fallback`) si el modelo falla, el breaker está abierto, la respuesta es incoherente o el pánico está activo.
- **model-service**: gRPC `fraude.v1`, carga el alias `champion` de MLflow, se recarga solo y enruta un porcentaje al `candidate` (canary).
- **Workers**: `audit` (auditoría inmutable), `feature-updater` (Redis), `case-service` (casos y SHAP), `notifier` (webhook simulado) y `anomaly` (IsolationForest).
- **drift-monitor**: PSI por variable, reentrenamiento con datos recientes etiquetados, compuerta (AUC-PR, recall a 1 % FPR, p99 en sombra), aprobación, canary del 10 % y rollback automático.
- **Observabilidad**: tres tableros y cinco alertas (p99, fallback, 5xx, PSI y desviación de la tasa de bloqueo) aprovisionados por archivos.

## Resultados medidos

Todas las cifras salen de ejecuciones reales y están en `results/`.

**Modelo** (conjunto de prueba de 42,722 filas y 74 fraudes; `results/metrics.json`):

| Métrica | Valor |
|---|---|
| AUC-PR / AUC-ROC | 0,8516 / 0,9776 |
| Recall a 1 % de falsos positivos | 0,8784 |
| Precisión / recall con umbral 0,7 | 0,9077 / 0,7973 |
| Fraude efectivo (fraude aprobado / total) | 0,035 % (meta del caso: < 0,1 %) |
| Falsos positivos (legítimas bloqueadas / bloqueos) | 9,2 % (meta del caso: < 5 %) |

Las métricas están calculadas con los umbrales de decisión 0,3 / 0,7 sobre el conjunto de prueba separado; los falsos positivos son 6 transacciones de 65 bloqueos, así que la cifra es poco estable.

**Inferencia gRPC** (1.000 llamadas secuenciales; `results/grpc_bench.json`): p99 de 0,196 ms frente a la meta de 15 ms, y diferencia de puntaje con el modelo entrenado de 0.0.

**Carga** (Locust, 60 s de calentamiento y 5 min de estado estable, 4 réplicas de la API, latencia medida en el cliente incluyendo Nginx; `results/locust_*_summary.json`):

| Escenario | TPS obj. | TPS real | p50 (ms) | p95 (ms) | p99 (ms) | Error (%) | Fallback (%) |
|---|---|---|---|---|---|---|---|
| Nominal | 2,3 | 2,3 | 11 | 16 | 23 | 0,0 | 0,0 |
| Carga alta | 100,0 | 100,0 | 12 | 17 | 21 | 0,0 | 0,0 |
| Pico | 1.000,0 | 947,9 | 24 | 140 | 200 | 0,0 | 21,6 |
| Degradado (reglas) | 100,0 | 100,0 | 11 | 15 | 19 | 0,0 | 100,0 |

El generador de carga, Nginx, la API, el modelo y los workers comparten las CPU de un solo portátil, así que el pico mide el sistema completo en una máquina, no un despliegue real. En el pico, Locust redondea los percentiles sobre 100 ms a múltiplos de 10 ms; el fallback del pico son llamadas al modelo que superan los 60 ms cuando la CPU se satura (la respuesta sigue siendo válida y el error es 0 %). Con 100 TPS el fallback es 0 %.

**Presupuesto de latencia en el pico** (p99 sobre el estado estable del escenario pico; `results/evidence_tables.json`): API completa 179 ms, lectura Redis 18,7 ms (EP2: 3 ms), llamada gRPC 48 ms, inferencia 38,8 ms (EP2: 15 ms; en el benchmark aislado fue de 0,20 ms) y hasta 15.571 mensajes listos en las colas. Conclusión: con 100 TPS el p99 es de 21 ms y cumple las dos metas (caso: < 90 ms; EP2: < 200 ms); a unos 948 TPS el p99 llega a unos 200 ms y **no cumple la meta del caso**, porque en esa máquina la CPU se satura y el cuello de botella aparece en Redis, gRPC e inferencia a la vez. Sostener los 1.000 TPS del caso requiere más CPU que un portátil compartido con el generador de carga.

**Pruebas** (`results/pytest_report.xml`): 46 de 46 pasan (28 unitarias de Luhn, guardrails, breaker, umbrales, reglas y PSI, y los 15 casos TC-01…TC-15 contra el sistema levantado, incluidos el modelo detenido, la latencia inyectada, la ráfaga con 429, el mensaje venenoso, la auditoría inmutable, el pánico, el drift con alerta y el canary degradado con rollback).

**Ciclo de drift** (`results/drift_cycle_events.json`): con 2σ de desplazamiento en 6 variables el PSI máximo pasó de 0,013 a más de 5; el monitor reentrenó con 4,499 filas etiquetadas recientes, el candidato v2 pasó la compuerta (AUC-PR 0,987 frente a 0,956 del campeón en datos recientes), corrió en canary 2 minutos y fue promovido. TC-15 comprueba el camino contrario: un candidato degradado en canary se revierte solo (error de 10 %, el campeón no cambia).

## Defectos que encontró la propia verificación

- Tras la sobrecarga del pico, el canal de publicación a RabbitMQ de dos réplicas quedó roto y perdió eventos; ahora se reabre y reintenta (métrica `events_publish_failed_total`). Se repitieron el pico y el degradado: 0 fallos de publicación.
- `x-delivery-limit: 3` permite 3 reentregas además de la primera; el consumidor rechaza al tercer intento para cumplir «3 intentos antes de la DLQ».
- Condiciones de carrera encontradas y corregidas: descarga concurrente del modelo para SHAP, y la pausa de reentrenamientos en TC-15.

## Limitaciones

- Una sola máquina: no hay alta disponibilidad real, y las cifras de latencia del pico incluyen la competencia por CPU entre generador de carga y sistema.
- El dataset está en euros de 2013 y sin id de cliente: `amount_clp = round(Amount × 1000)` y los 2.000 clientes sintéticos son supuestos de simulación.
- No hay mTLS entre servicios (solo TLS en el gateway) ni gestión de secretos: las claves del repositorio son de demo.
- Los valores de reentrenamiento del `.env.example` son de demo (500 etiquetas, 0 h, aprobación automática); los de diseño son 5.000, 24 h y aprobación manual.
- Con enfriamiento 0, el monitor puede encadenar reentrenamientos mientras la referencia converge; el enfriamiento de 24 h lo evita.
- El «fraude efectivo» y los falsos positivos de los tableros usan las etiquetas disponibles (simulador y veredictos); las transacciones sin etiqueta cuentan como no fraude.

## Estructura

`proto/` contrato gRPC · `services/` (common, trainer, model_service, scoring_api, workers, drift_monitor, simulator) · `infra/` (nginx, postgres, rabbitmq, prometheus, grafana) · `tests/` · `scripts/` · `results/` evidencia · `docs/decisiones.md`.
