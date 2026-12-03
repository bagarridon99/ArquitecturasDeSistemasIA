# Escudo Digital — Examen Final Transversal (ITY1102)

**Detección de fraude en tiempo real para PagoSeguro, desplegada en AWS.**
Integrantes: Bastián Garrido · José Concha · Benjamín Stagnaro · Docente: Karla Marilyn Roco · Duoc UC, 2026.

Cada vez que un cliente paga, el core de pagos consulta a Escudo Digital. Un modelo de aprendizaje supervisado (XGBoost) puntúa la transacción y la API responde **solo la decisión**: `approve`, `review` o `block`. El puntaje nunca sale del sistema. Si el modelo no responde a tiempo, decide un conjunto de reglas (`mode: fallback`), así que el pago nunca queda sin respuesta. Todo lo que no es urgente (auditoría, casos de revisión con explicación SHAP, deriva y reentrenamiento) ocurre después, por eventos.

| | |
|---|---|
| Panel web del sistema | https://3.140.174.87/ |
| API (Swagger / OpenAPI) | https://3.140.174.87/docs |
| Monitoreo (Grafana) | https://3.140.174.87/grafana/ |
| Documentación arc42 y decisiones | [docs/decisiones.md](docs/decisiones.md) · contratos y fases en [CLAUDE.md](CLAUDE.md) |

El certificado TLS es autofirmado: el navegador pide aceptar la excepción. Las claves de API y de Grafana no están en el repositorio (ver [Acceso](#acceso)). La instancia se apaga fuera de las sesiones de trabajo para no gastar crédito.

## Cómo funciona

```
Core de pagos ──HTTPS──► Nginx (TLS, límite de tasa, panel web)
                            │
                            ▼
                     scoring-api ×2 (FastAPI) ──gRPC 60 ms──► model-service (XGBoost)
                      │  valida y autentica      ◄─ score ─┘        ▲ alias champion
                      │  lee Redis (ventana 5 min)                  │
                      │  decide: <0,3 approve · 0,3–0,7 review · >0,7 block
                      │  si el modelo falla → reglas (fallback)     MLflow
                      ▼
               RabbitMQ fraud.events ──► workers: auditoría · features · casos+SHAP · notificaciones · anomalías
                                              │
                                              ▼
                                   PostgreSQL (audit_log inmutable, casos, etiquetas)
               drift-monitor: PSI por variable → reentrena → compuerta → aprobación → canary 10 % → rollback
Prometheus ◄── métricas de todos los servicios ──► Grafana (Técnico, Modelo, Negocio + alertas)
```

1. **Entrada segura.** Nginx termina TLS 1.2/1.3, aplica el límite de tasa (429) y reparte entre dos réplicas de la API. Es lo único expuesto: puertos 80 y 443.
2. **Validación.** La API exige `X-API-Key` con rol (`core`, `analyst`, `supervisor`): 401 sin clave, 403 sin el rol. Rechaza con 422 cualquier campo que contenga un número de tarjeta válido (Luhn) y nunca lo registra.
3. **Decisión en milisegundos.** Lee la velocidad del cliente en Redis y llama al modelo por gRPC con timeout de 60 ms y plazo total de 180 ms. Un circuit breaker corta las llamadas si el modelo falla y decide por reglas.
4. **Todo lo demás, por eventos.** La decisión se publica en RabbitMQ (colas quorum con cola de mensajes fallidos). Los workers escriben la auditoría inmutable, crean casos con su explicación SHAP y alimentan el monitor de deriva.
5. **El modelo se cuida solo.** Si la distribución de los datos cambia (PSI > 0,2), se entrena un candidato que debe superar una compuerta de calidad y pasar por un canary del 10 % antes de reemplazar al actual; si empeora, se revierte.

## Despliegue en AWS

| Recurso | Uso |
|---|---|
| **EC2** `m7i-flex.large` (2 vCPU, 8 GiB), us-east-2 | Ejecuta los 16 contenedores con Docker Compose. Elastic IP 3.140.174.87, EBS cifrado, IMDSv2 |
| **Security Group** | Entrada solo 80/443. Sin SSH: administración por SSM Session Manager y Run Command |
| **S3** | Dataset, artefactos de SageMaker y evidencia. Acceso público bloqueado, cifrado, solo TLS |
| **SSM Parameter Store** | 8 secretos (claves de API, contraseñas) generados por Terraform |
| **IAM + OIDC** | GitHub Actions asume un rol temporal: no hay llaves de AWS guardadas |
| **SageMaker** | Training Job con el contenedor XGBoost de AWS y prueba de un endpoint Serverless (eliminado tras medir) |
| **Terraform** | 32 recursos en `infra/terraform`; `terraform plan` sin diferencias con lo real |

**CI/CD** (`.github/workflows/ci-cd.yml`). Cada push a `main` corre: pruebas unitarias → `docker compose build` → despliegue por SSM (`infra/ec2/deploy.sh` actualiza el código, carga los secretos de SSM y levanta los servicios) → prueba de humo interna (si falla, **rollback automático** al commit anterior) → prueba de humo externa por HTTPS. Una ejecución completa toma unos 4,5 minutos.

**Monitoreo.** Grafana tiene tres tableros aprovisionados (Técnico, Modelo, Negocio) y cinco alertas: p99 > 180 ms, fallback > 1 %, errores 5xx > 0,5 %, PSI > 0,2 y desviación de la tasa de bloqueo. El panel web (`/`) muestra el estado en vivo, una consola para enviar transacciones, la cola de revisión y la evidencia medida.

## Resultados medidos en AWS

Todas las cifras salen de ejecuciones reales y están en [`results/aws/`](results/aws).

**Modelo** (XGBoost, partición estratificada 70/15/15 del dataset Kaggle Credit Card Fraud; prueba: 42.722 transacciones, 74 fraudes)

| Métrica | Valor | Meta |
|---|---|---|
| AUC-PR / AUC-ROC | 0,852 / 0,978 | > 0,7 |
| Recall con 1 % de falsos positivos | 87,8 % | — |
| Fraude efectivo (fraude aprobado / total) | 0,035 % | < 0,1 % ✔ |
| Falsos positivos (legítimas bloqueadas / bloqueos) | 9,2 % | < 5 % ✘ |
| Inferencia gRPC, p99 de 1.000 llamadas | 1,31 ms | ≤ 15 ms ✔ |

**Carga** (Locust en la misma instancia, 60 s de calentamiento + 300 s estables, 2 réplicas de la API)

| Escenario | TPS real | p50 | p95 | p99 | Error | Fallback |
|---|---|---|---|---|---|---|
| Nominal (2,3 TPS) | 2,3 | 12 ms | 24 ms | 33 ms | 0 % | 0 % |
| Alta (100 TPS) | 99,4 | 19 ms | 69 ms | 120 ms | 0 % | 0,08 % |
| Pico (1.000 TPS) | 798 ofrecidas | — | — | 390 ms | 98,7 % | — |
| Modelo detenido (simulador, 15 TPS) | 15,0 | 7,6 ms | 16,9 ms | 20,9 ms | 0 % | 100 % |

- A carga nominal se cumplen las dos metas de latencia (caso < 90 ms y EP2 < 200 ms). A 100 TPS se cumple la de la EP2, pero no la del caso.
- **El pico de 1.000 TPS no se sostiene** en 2 vCPU (con el generador de carga en la misma máquina): Nginx responde 502. La capacidad sin errores es **99,4 TPS, unos 8,6 millones de transacciones al día**, frente a las 200.000 diarias de PagoSeguro. Para 1.000 TPS hacen falta más vCPU o réplicas en otras instancias.
- Con el modelo caído, el 100 % de las decisiones sale por reglas, sin errores y dentro del plazo de 180 ms.

**Pruebas.** 46 de 46 pasan en AWS (28 unitarias y 18 de integración con los casos TC-01 a TC-15: legítima, fraude, zona gris, 401, 422, NaN, modelo caído, latencia, 429, mensaje venenoso, respuesta sin puntaje, auditoría inmutable, pánico, deriva y canary con rollback). Además: solo los puertos 80 y 443 abiertos desde Internet (`scripts/eft_security_check.sh`), permisos del rol de la instancia acotados, y apagado y encendido de la EC2 con recuperación automática en 47 s.

**SageMaker.** Training Job de 89 s facturables en `ml.g5.xlarge` (≈ USD 0,035; la cuenta nueva tenía cuota 0 para instancias de CPU), AUC-PR 0,841. El endpoint Serverless respondió con p50 de 208 ms y 910 ms de arranque en frío. La inferencia de producción sigue en el servicio gRPC de la EC2 porque responde en ~1 ms frente a 208 ms de mediana del endpoint y no agrega costo fijo.

**Costo estimado** con tarifa de lista: ≈ USD 76 al mes encendida 24/7, ≈ USD 23 al mes con unas 40 h de uso a la semana. Lo cubre el crédito del Free Plan.

## Acceso

```bash
# Claves (viven en SSM Parameter Store; perfil de la cuenta del EFT)
aws ssm get-parameter --name /escudo/api_key_core --with-decryption --query Parameter.Value --output text --profile escudo --region us-east-2
aws ssm get-parameter --name /escudo/api_key_analyst --with-decryption --query Parameter.Value --output text --profile escudo --region us-east-2
aws ssm get-parameter --name /escudo/grafana_admin_password --with-decryption --query Parameter.Value --output text --profile escudo --region us-east-2   # usuario admin

# Probar la API
curl -sk -H "X-API-Key: $CLAVE_CORE" -H "Content-Type: application/json" \
  -d @tests/fixtures/legit.json https://3.140.174.87/v1/score
# {"transaction_id":"fixture-legit-0001","decision":"approve","mode":"model"}

# Encender y apagar la instancia (la IP se conserva; el sistema vuelve solo en ~1 min)
aws ec2 start-instances --instance-ids i-04beb13f1b7f54177 --profile escudo --region us-east-2
aws ec2 stop-instances  --instance-ids i-04beb13f1b7f54177 --profile escudo --region us-east-2
```

## Reproducir desde cero

```bash
cd infra/terraform && AWS_PROFILE=escudo terraform init && AWS_PROFILE=escudo terraform apply   # infraestructura
aws s3 cp data/creditcard.csv s3://escudo-digital-<cuenta>/raw/ --profile escudo               # dataset (no se versiona)
git push origin main                                     # el pipeline despliega y prueba
AWS_PROFILE=escudo python scripts/sagemaker_eft.py      # Training Job y endpoint Serverless (se borra solo)
terraform destroy                                        # borrar todo al terminar
```

El dataset es [Credit Card Fraud Detection](https://www.kaggle.com/datasets/mlg-ulb/creditcardfraud) (Kaggle, mlg-ulb): 284.807 transacciones con 492 fraudes. Se descarga a mano y se deja en `data/creditcard.csv`.

## Ejecutar en local (EP3)

La misma pila corre en un computador con Docker Desktop (6 GB de RAM o más):

```bash
make up        # crea .env, genera el certificado y levanta todo
make train     # entrena, registra en MLflow (alias champion) y escribe results/
make test      # 46 pruebas (results/pytest_report.xml)
make load SCENARIO=peak   # nominal | high | peak | degraded
make down
```

Gateway en http://localhost:8080 y https://localhost:8443, Grafana en http://localhost:3000 (admin/admin), MLflow en http://localhost:5001 y RabbitMQ en http://localhost:15672. Las claves de demostración están en `.env.example`. Los resultados de la etapa local están en `results/` y los de AWS en `results/aws/`.

## Limitaciones

- Un solo nodo y una sola zona: no hay alta disponibilidad real ni se sostienen 1.000 TPS.
- PostgreSQL corre en la instancia: si se pierde la EC2, se pierde la auditoría (en producción iría en RDS con copia en S3).
- Certificado autofirmado, sin mTLS entre servicios y sin CloudWatch ni alarma de presupuesto.
- El dataset es de 2013, en euros y sin identificador de cliente: los montos en CLP (`Amount × 1000`) y los 2.000 clientes son supuestos de simulación.
- Falsos positivos de 9,2 % sobre 65 bloqueos: no alcanzan la meta del 5 % y la cifra es poco estable con tan pocos casos.

## Estructura

`services/` (scoring_api, model_service, workers, drift_monitor, trainer, simulator, common) · `frontend/` panel web · `proto/` contrato gRPC · `infra/` (terraform, ec2, nginx, postgres, rabbitmq, prometheus, grafana) · `.github/workflows/` CI/CD · `tests/` · `scripts/` · `results/` evidencia (local) y `results/aws/` (AWS) · `docs/decisiones.md`.

Desarrollo asistido con Claude (Anthropic); el uso de IA está declarado en la documentación arc42.
