#!/bin/sh
# Run the tests and the four load scenarios, then collect the values for the report tables.
#   sh scripts/collect_evidence.sh               # everything (about 40 minutes)
#   sh scripts/collect_evidence.sh --tables-only # only rebuild the tables from existing results/
# Needs the stack up (make up) and the model trained (make train).
set -e
cd "$(dirname "$0")/.."

if [ "$1" != "--tables-only" ]; then
  echo "== gRPC benchmark"
  docker compose --profile tools run --rm --no-deps bench
  echo "== tests"
  make test
  for scenario in nominal high peak degraded; do
    echo "== load: $scenario"
    sh scripts/run_load.sh "$scenario"
  done
fi

echo "== tables for the report"
docker compose --profile tools run --rm --no-deps --entrypoint python \
  -v "$PWD/scripts:/app/scripts:ro" simulator /app/scripts/collect_tables.py
