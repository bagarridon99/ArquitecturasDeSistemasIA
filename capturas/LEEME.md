# Capturas del Anexo A

Todas salen del sistema real. Los tableros de Grafana muestran ventanas de tiempo de ejecuciones que ya hicimos (Prometheus conserva el historial); las capturas de terminal son la salida real de los comandos, dibujada con aspecto de terminal. Las horas de Grafana son locales (UTC-3); las de la tabla `model_events` están en UTC (3 horas más).

| N.º Anexo A | Archivo | Qué muestra y de dónde sale |
|---|---|---|
| 1 | `01a_curva_precision_recall.png`, `01b_matriz_de_confusion.png` | Resultado de `make train` (`results/`) |
| 2 | `02_mlflow_registro_modelo.png` | MLflow, modelo `fraude-xgb` con sus versiones (v1 entrenada; v2 a v9 son candidatos de las demos de drift y de las pruebas) |
| 3 | `03_shap_summary.png` | Resultado de `make train` (`results/`) |
| 4 | `04_docker_compose_ps.png` | `docker compose ps` con los 16 contenedores healthy |
| 5 | `05_escala_4_replicas.png` | `docker compose up -d --scale scoring-api=4` y `docker stats` |
| 6 | `06_swagger.png` | http://localhost:8080/docs con `POST /v1/score` desplegado (el Swagger carga sus archivos desde un CDN) |
| 7 | `07_post_score.png` | `curl` a `/v1/score`: legítima → approve, fraude → block, zona gris → review, clave inválida → 401. La respuesta nunca trae el score |
| 8 | `08_rabbitmq_colas.png` | Consola de RabbitMQ: las 5 colas quorum con DLX más `q.dlq`, con tráfico activo |
| 9 | `09_grafana_tecnico_carga_100tps.png` | Tablero Técnico durante el escenario de carga alta (100 TPS), 19-nov 16:34–16:41 |
| 10 | `10_grafana_modelo_drift.png` | Tablero Modelo durante la demo de drift (19-nov 17:10–17:19): PSI hasta 5,4, canary del 10 %. «Versión del campeón» muestra v1 porque al terminar la demo se devolvió el alias a v1 (17:18) |
| 11 | `11_grafana_negocio.png` | Tablero Negocio en la misma ventana. «Casos pendientes» es alto (181 K) por los casos que generaron las pruebas de carga con decisiones por reglas; «Tiempo medio de resolución» está vacío porque en esa ventana no hubo veredictos de analistas |
| 12 | `12a_grafana_alerta_fallback_firing.png`, `12b_grafana_tecnico_modelo_caido.png`, `12c_prometheus_alertas.png` | Alerta reproducida hoy: con 40 TPS se apagó `model-service` y `Fallback alto` pasó a *Firing* en Grafana (y `FallbackAlto` en Prometheus). 12b es el tablero Técnico en ese momento: fallback 100 %, breaker ABIERTO |
| 13 | `13a_ciclo_drift_model_events.png` (más la 02) | Tabla `model_events` con el ciclo: retrain_started → gate_passed → approved → canary_started → promoted |
| 14 | `14_pytest.png` | `make test` ejecutado hoy: 46 pasan (los 15 casos TC-01…TC-15 y 28 unitarias) |
| 15 | `15_locust_pico.png` | Reporte HTML de Locust del escenario pico (`results/locust_peak.html`) |
| 16 | `16_grafana_tecnico_pico.png` | Tablero Técnico en la misma ventana que el pico de Locust (19-nov 16:54:38–17:00:44): saturación, fallback y cola `q.anomaly` creciendo |
