#!/bin/sh
# Run one load scenario: sh scripts/run_load.sh nominal|high|peak|degraded
# Uses 4 API replicas (--no-deps keeps the scale: `run` would reset it to the default); the degraded scenario stops the model service for the run.
set -e
SCENARIO="${1:-nominal}"
case "$SCENARIO" in
  nominal|high|peak|degraded) ;;
  *) echo "usage: $0 nominal|high|peak|degraded" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/.."
REPLICAS="${API_REPLICAS:-4}"

docker compose up -d --scale scoring-api="$REPLICAS" --wait >/dev/null
if [ "$SCENARIO" = "degraded" ]; then
  trap 'docker compose start model-service >/dev/null' EXIT
  docker compose stop model-service >/dev/null
  sleep 3
fi
START=$(date +%s)
# Locust exits non-zero when requests fail; keep going so the time window is always written.
RC=0
docker compose --profile tools run --rm --build --no-deps \
  -e SCENARIO="$SCENARIO" -e API_REPLICAS="$REPLICAS" loadtest || RC=$?
# Time window of the run (epoch seconds), used to query Prometheus for the same period.
echo "{\"start\": $START, \"end\": $(date +%s)}" > "results/locust_${SCENARIO}_window.json"
exit $RC
