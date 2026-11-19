"""Launch Locust for a scenario: SCENARIO=nominal|high|peak|degraded python -m simulator.run_load"""
import math
import os
import sys

from common.config import LOAD_SCENARIOS, LOAD_STEADY_S, LOAD_WARMUP_S, RESULTS_DIR


def main():
    scenario = os.environ.get("SCENARIO", "nominal")
    if scenario not in LOAD_SCENARIOS:
        sys.exit(f"unknown scenario {scenario!r}; choose one of {', '.join(LOAD_SCENARIOS)}")
    tps = LOAD_SCENARIOS[scenario]
    users = 1 if tps < 10 else math.ceil(tps / 10)   # about 10 requests per second per user
    processes = 4 if tps >= 500 else 1
    cmd = ["locust", "-f", "/app/services/simulator/locustfile.py", "--headless",
           "-u", str(users), "-r", str(users),
           "--run-time", f"{LOAD_WARMUP_S + LOAD_STEADY_S}s",
           "--csv", str(RESULTS_DIR / f"locust_{scenario}"),
           "--html", str(RESULTS_DIR / f"locust_{scenario}.html")]
    if processes > 1:
        cmd += ["--processes", str(processes)]
    env = dict(os.environ, SCENARIO=scenario, TARGET_TPS=str(tps), LOCUST_USERS=str(users))
    os.execvpe("locust", cmd, env)


if __name__ == "__main__":
    main()
