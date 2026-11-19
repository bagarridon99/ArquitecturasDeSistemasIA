# Decisiones

- Fase 0: MLflow se publica en el puerto 5001 del host (`MLFLOW_PORT`) porque el 5000 lo ocupa AirPlay en macOS; dentro de la red sigue en 5000.
- Fase 0: el backend de MLflow es SQLite en un volumen y los artefactos se sirven por el propio servidor (`--serve-artifacts`); es lo más simple para uso local.
- Fase 0: los stubs gRPC se generan con `make proto` en `services/common/gen/` y se versionan, para que el clon limpio no dependa de generarlos antes de construir.
- Fase 0: el `.proto` sigue el contrato de CLAUDE.md; los documentos arc42 locales no incluyen el texto de EP2 §7.5, así que no hubo diferencias que ajustar.
- Fase 0: las imágenes de infraestructura se fijan por versión para que el entorno sea reproducible.
