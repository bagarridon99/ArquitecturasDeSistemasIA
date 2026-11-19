#!/bin/sh
# Passes role passwords from the environment to init.sql (SQL files cannot read env vars).
set -e
psql -v ON_ERROR_STOP=1 -v app_pw="$APP_DB_PASSWORD" -v ro_pw="$RO_DB_PASSWORD" \
  --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -f /sql/init.sql
