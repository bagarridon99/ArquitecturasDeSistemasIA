"""Summarise the 1/2/4-replica scaling runs into results/escalado_replicas.json.

Inputs: results/scaling_<n>/locust_peak_summary.json (Locust), CPU samples of the
scoring-api containers (/tmp/cpu_<n>.txt) and of every container (/tmp/all_stats.txt).
Cost: EP2 reference list prices implied by its table (Fargate ARM: 886 USD = 30 vCPU x 730 h
x 0.03238 + 68 GB x 730 h x 0.00356), applied to the measured CPU and memory of the whole
stack (the load generator excluded).
"""
import json
import re
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

RESULTS = Path(sys.argv[1] if len(sys.argv) > 1 else "results")
LOG = Path("/tmp/scaling_all.log")
VCPU_H, GB_H = 0.03238, 0.00356


def mib(text: str) -> float:
    value, unit = re.match(r"([\d.]+)(\w+)", text).groups()
    return float(value) * {"B": 1 / 1048576, "kB": 1 / 1024, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024}[unit]


def stamp(hhmmss: str) -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    return int(datetime.strptime(f"{today} {hhmmss}", "%Y-%m-%d %H:%M:%S").timestamp())


# window of every run (epoch seconds) from the runner log
starts, ends = {}, {}
for line in LOG.read_text().splitlines():
    m = re.match(r"== replicas (\d+) (\S+)", line)
    if m:
        starts[int(m.group(1))] = stamp(m.group(2))
    m = re.match(r"done (\d+) (\S+)", line)
    if m:
        ends[int(m.group(1))] = stamp(m.group(2))

out = {"escalado": [], "supuestos": "30 s de calentamiento y 120 s de estado estable por corrida; escenario de pico (objetivo 1.000 TPS)"}
for n in (1, 2, 4):
    summary = json.loads((RESULTS / f"scaling_{n}" / "locust_peak_summary.json").read_text())
    samples = [float(l.split()[-1].rstrip("%")) for l in Path(f"/tmp/cpu_{n}.txt").read_text().splitlines() if l.strip()]
    out["escalado"].append({
        "replicas": n, "tps_real": summary["achieved_tps"], "p50_ms": summary["p50_ms"], "p95_ms": summary["p95_ms"],
        "p99_ms": summary["p99_ms"], "error_pct": summary["error_pct"], "fallback_pct": summary["fallback_pct"],
        "cpu_media_por_replica_pct": round(statistics.mean(samples), 1) if samples else None,
        "requests": summary["requests"], "failures": summary["failures"],
    })

# whole-stack consumption during the 4-replica run (steady part)
by_ts = defaultdict(lambda: [0.0, 0.0])
t0, t1 = starts[4] + 55, ends[4]
for line in Path("/tmp/all_stats.txt").read_text().splitlines():
    parts = line.split()
    if len(parts) < 5:
        continue
    ts, name, cpu, mem = int(parts[0]), parts[1], parts[2], parts[3]
    if not (t0 <= ts <= t1) or "loadtest" in name or "simulator" in name:
        continue
    by_ts[ts][0] += float(cpu.rstrip("%")) / 100
    by_ts[ts][1] += mib(mem) / 1024
cores = statistics.mean(v[0] for v in by_ts.values())
gb = statistics.mean(v[1] for v in by_ts.values())
tps = next(r["tps_real"] for r in out["escalado"] if r["replicas"] == 4)
hours_per_million = (1_000_000 / tps) / 3600
out["pila_completa_4_replicas"] = {
    "muestras": len(by_ts), "vcpu_medias": round(cores, 2), "memoria_gb_media": round(gb, 2),
    "tps": tps, "cpu_h_por_millon": round(cores * hours_per_million, 3),
    "costo_usd_por_millon": round((cores * VCPU_H + gb * GB_H) * hours_per_million, 3),
    "tarifas_usd": {"vcpu_hora": VCPU_H, "gb_hora": GB_H},
}
(RESULTS / "escalado_replicas.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
print(json.dumps(out, indent=2, ensure_ascii=False))
