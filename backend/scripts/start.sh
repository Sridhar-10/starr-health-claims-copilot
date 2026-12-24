#!/bin/sh
# Container entrypoint: migrate, make sure the policies are loaded, serve.
# Everything here is idempotent, so restarts and redeploys are safe.
set -eu
cd "$(dirname "$0")/.."

alembic upgrade head
python scripts/ingest_policies.py --policy-dir "${POLICY_DIR:-/app/backend/policies}"

# One worker: evaluation jobs run in-process and resume from the database on start-up.
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" \
    --proxy-headers --forwarded-allow-ips='*'
