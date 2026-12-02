#!/bin/sh
# Wait for Postgres, seed it once, then serve.
set -eu

echo "waiting for postgres..."
tries=0
until python -c "
import os, sys, psycopg
try:
    psycopg.connect(os.environ['DEMO_DSN'], connect_timeout=3).close()
except Exception as exc:
    print(exc, file=sys.stderr); sys.exit(1)
" 2>/dev/null; do
  tries=$((tries + 1))
  if [ "$tries" -ge 40 ]; then
    echo "postgres did not come up after 40 tries; giving up" >&2
    exit 1
  fi
  sleep 2
done
echo "postgres is up"

# Seed only if the schema is absent, so a restart does not wipe the data.
# seed.py itself is destructive (DROP TABLE), so it must not run unconditionally.
needs_seed=$(python -c "
import os, psycopg
with psycopg.connect(os.environ['DEMO_DSN']) as conn, conn.cursor() as cur:
    cur.execute(\"SELECT to_regclass('public.customers') IS NULL\")
    print('yes' if cur.fetchone()[0] else 'no')
")

if [ "$needs_seed" = "yes" ]; then
  echo "seeding database..."
  python seed.py
else
  echo "schema already present; skipping seed"
fi

# Why a single worker with many threads, rather than several workers:
#
#   * The admin settings live in a module-level dict in server.py. With more than
#     one worker each gets its own copy, so saving on /settings would change the
#     report for only one of them — intermittently, depending on which worker
#     answered. One worker keeps that correct.
#   * OpenTelemetry would otherwise report one service.instance.id per worker.
#
# Threads still give concurrency, which the SSE trace endpoint needs: it holds a
# connection open for the whole run.
#
# --timeout 300 because the whole point of this app is being slow. At the maximum
# 100 ms latency setting a report takes about two minutes, and gunicorn's default
# 30 s would kill the worker mid-request.
exec opentelemetry-instrument \
  gunicorn \
    --bind "0.0.0.0:${PORT:-5001}" \
    --worker-class gthread \
    --workers 1 \
    --threads "${GUNICORN_THREADS:-16}" \
    --timeout "${GUNICORN_TIMEOUT:-300}" \
    --graceful-timeout 30 \
    --access-logfile - \
    --error-logfile - \
    server:app
