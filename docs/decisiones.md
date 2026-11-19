# Decisiones

- Fase 0: MLflow se publica en el puerto 5001 del host (`MLFLOW_PORT`) porque el 5000 lo ocupa AirPlay en macOS; dentro de la red sigue en 5000.
- Fase 0: el backend de MLflow es SQLite en un volumen y los artefactos se sirven por el propio servidor (`--serve-artifacts`); es lo más simple para uso local.
- Fase 0: los stubs gRPC se generan con `make proto` en `services/common/gen/` y se versionan, para que el clon limpio no dependa de generarlos antes de construir.
- Fase 0: el `.proto` sigue el contrato de CLAUDE.md; los documentos arc42 locales no incluyen el texto de EP2 §7.5, así que no hubo diferencias que ajustar.
- Fase 0: las imágenes de infraestructura se fijan por versión para que el entorno sea reproducible.
- Fase 1: `Time` se descarta porque es el segundo transcurrido desde la primera transacción del dataset (no existe en producción) y no generaliza fuera de esos dos días.
- Fase 1: partición 70/15/15 estratificada con semilla 42; el booster se corta en la mejor iteración para que cualquier consumidor prediga igual, sin depender del early stopping.
- Fase 1: las métricas a 0,7 usan `score > 0,7` (bloqueo) y a 0,3 usan `score >= 0,3` (revisión o bloqueo), coherente con los umbrales de decisión.
- Fase 1: el ONNX se exporta con onnxmltools y se conserva solo si la paridad con el modelo nativo es ≤ 1e-4 (medido: 1,8e-07); el servicio de inferencia usa el modelo nativo.
- Fase 1: el detector de anomalías (IsolationForest, entrenado sobre train) se guarda en `models/champion/iforest.joblib`; se marca anomalía bajo el cuantil 0,1 % de los puntajes de train.
- Fase 1: `onnxconverter-common` 1.15.0 porque la 1.14 fija protobuf 3.20.2 y choca con grpcio-tools y mlflow.
- Fase 2: el enrutamiento canary usa `crc32(transaction_id)` en lugar de `hash()` porque el `hash` de Python cambia entre procesos y haría que una misma transacción caiga en versiones distintas.
- Fase 2: las banderas de operación (`canary_pct`, latencia inyectada, NaN inyectado, retraso del candidato) viven en Redis y el servicio las lee cada 1 s; así las pruebas TC-06, TC-08 y TC-15 no necesitan reiniciar nada.
- Fase 2: `model_inference_ms` incluye la latencia inyectada, para que el tablero refleje un modelo lento.
