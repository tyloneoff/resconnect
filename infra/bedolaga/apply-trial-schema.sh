#!/bin/sh
set -eu

exec psql \
  --host="${POSTGRES_HOST}" \
  --port="${POSTGRES_PORT}" \
  --username="${POSTGRES_USER}" \
  --dbname="${POSTGRES_DB}" \
  --set=ON_ERROR_STOP=1 \
  --set=trial_runtime_password="${TRIAL_POSTGRES_PASSWORD}" \
  --file=/schema/trial-fulfillment-schema.sql
