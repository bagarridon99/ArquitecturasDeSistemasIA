# Escudo Digital (ITY1102 · EP3)

Sistema de detección de fraude en transacciones en tiempo real para el caso PagoSeguro. Implementa el diseño de las EP1/EP2 y corre en local con Docker Compose; Grafana es la interfaz. El detalle de contratos, constantes y fases está en [CLAUDE.md](CLAUDE.md).

Estado: **Fase 0 (esqueleto)**.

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
