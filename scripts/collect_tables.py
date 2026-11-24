"""Collect the measured values the technical report needs into results/evidence_tables.json
and results/evidence_load.csv. Reads results/*.json|csv and queries Prometheus for the
latency budget of the peak run.

  docker compose --profile tools run --rm --no-deps --entrypoint python simulator /app/scripts/collect_tables.py
"""
import csv
import json
import urllib.parse
import urllib.request

from common.config import LATENCY_GOAL_CASE_P99_S, LATENCY_GOAL_EP2_P99_S, PROMETHEUS_URL, RESULTS_DIR

SCENARIOS = [("nominal", "Nominal"), ("high", "Carga alta"), ("peak", "Pico"), ("degraded", "Degradado (reglas)")]


def prom(query: str, at: int | None = None):
    params = {"query": query}
    if at:
        params["time"] = at
    url = f"{PROMETHEUS_URL}/api/v1/query?" + urllib.parse.urlencode(params)
    try:
        result = json.load(urllib.request.urlopen(url, timeout=10))["data"]["result"]
    except Exception:
        return None
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if value != value else value


def ms(seconds):
    return None if seconds is None else round(seconds * 1000, 2)


def load_summaries() -> list[dict]:
    rows = []
    for key, label in SCENARIOS:
        path = RESULTS_DIR / f"locust_{key}_summary.json"
        if path.exists():
            d = json.loads(path.read_text())
            rows.append({"escenario": label, "tps_objetivo": d["target_tps"], "tps_real": d["achieved_tps"],
                         "p50_ms": d["p50_ms"], "p95_ms": d["p95_ms"], "p99_ms": d["p99_ms"],
                         "error_pct": d["error_pct"], "fallback_pct": d["fallback_pct"],
                         "replicas_api": d["api_replicas"]})
    return rows


def latency_budget() -> dict:
    """p99 per step of the EP2 budget, over the steady period of the peak run."""
    window_file = RESULTS_DIR / "locust_peak_window.json"
    if not window_file.exists():
        return {}
    window = json.loads(window_file.read_text())
    end, span = window["end"], max(window["end"] - window["start"] - 60, 60)   # drop the 60 s warm-up
    rng = f"{span}s"

    def p99(metric):
        return prom(f"histogram_quantile(0.99, sum by (le) (rate({metric}_bucket[{rng}])))", end)

    return {
        "ventana_segundos": span,
        "api_total_p99_ms": ms(p99("scoring_request_duration_seconds")),
        "redis_p99_ms": ms(p99("redis_lookup_duration_seconds")),
        "grpc_call_p99_ms": ms(p99("grpc_call_duration_seconds")),
        "inferencia_modelo_p99_ms": round(p99("model_inference_ms") or 0, 2) or None,
        "presupuesto_ep2_ms": {"api": 10, "redis": 3, "inferencia": 15, "decision_evento": 7, "interno_total": 35},
        "cola_max_mensajes_listos": prom(f"max(max_over_time(sum by (queue) (rabbitmq_detailed_queue_messages_ready)[{rng}:5s]))", end),
        "mensajes_dlq_ahora": prom('sum(rabbitmq_detailed_queue_messages_ready{queue="q.dlq"})'),
    }


def main():
    loads = load_summaries()
    metrics = json.loads((RESULTS_DIR / "metrics.json").read_text())
    peak = next((r for r in loads if r["escenario"] == "Pico"), None)
    nominal = next((r for r in loads if r["escenario"] == "Nominal"), None)
    sustained = [r for r in loads if r["error_pct"] < 0.5 and r["escenario"] != "Degradado (reglas)"]
    best = max(sustained, key=lambda r: r["tps_real"], default=None)
    tables = {
        "indicadores_de_negocio_conjunto_de_prueba": {
            "fraude_efectivo": metrics["decisions"]["fraude_efectivo"],
            "falsos_positivos": metrics["decisions"]["falsos_positivos"],
            "auc_pr": metrics["auc_pr"], "recall_a_1pct_fpr": metrics["recall_at_1pct_fpr"],
        },
        "latencia_y_capacidad": {
            "tps_max_sostenido_con_error_menor_0_5pct": best["tps_real"] if best else None,
            "volumen_diario_equivalente": round(best["tps_real"] * 86400) if best else None,
            "p99_en_el_pico_ms": peak["p99_ms"] if peak else None,
            "cumple_caso_p99_menor_90ms": bool(peak and peak["p99_ms"] < LATENCY_GOAL_CASE_P99_S * 1000),
            "cumple_ep2_p99_menor_200ms": bool(peak and peak["p99_ms"] < LATENCY_GOAL_EP2_P99_S * 1000),
            "error_5xx_pct_en_el_pico": peak["error_pct"] if peak else None,
            "fallback_pct_en_nominal": nominal["fallback_pct"] if nominal else None,
        },
        "presupuesto_de_latencia": latency_budget(),
        "pruebas_de_carga": loads,
    }
    (RESULTS_DIR / "evidence_tables.json").write_text(json.dumps(tables, indent=2))
    with open(RESULTS_DIR / "evidence_load.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(loads[0]) if loads else [])
        writer.writeheader()
        writer.writerows(loads)
    print(json.dumps(tables, indent=2))


if __name__ == "__main__":
    main()
