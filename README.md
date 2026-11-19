# Escudo Digital (ITY1102 · EP3)

Sistema de detección de fraude en transacciones en tiempo real para el caso PagoSeguro. Implementa el diseño de las EP1/EP2 y corre en local con Docker Compose; Grafana es la interfaz. El detalle de contratos, constantes y fases está en [CLAUDE.md](CLAUDE.md).

Estado: **Fase 1 (entrenamiento)**.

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
