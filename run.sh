#!/usr/bin/env bash
# Run under the OpenTelemetry Python agent, exporting to New Relic.
#
#   ./run.sh                          the web server (default)
#   ./run.sh app.py --latency-ms 2    the command line, traced
#
# Configuration comes from .env — copy .env.example and add your license key.

set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f .env ]]; then
  echo "No .env found. Copy .env.example to .env and add your New Relic license key:" >&2
  echo "  cp .env.example .env" >&2
  exit 1
fi

# shellcheck disable=SC1091
source .env

if [[ -z "${OTEL_EXPORTER_OTLP_HEADERS:-}" || "$OTEL_EXPORTER_OTLP_HEADERS" == *YOUR_NEW_RELIC_LICENSE_KEY* ]]; then
  echo "OTEL_EXPORTER_OTLP_HEADERS still has the placeholder key. Edit .env." >&2
  exit 1
fi

target=("$@")
if [[ ${#target[@]} -eq 0 ]]; then
  target=(server.py)
fi

echo "service:  ${OTEL_SERVICE_NAME}"
echo "endpoint: ${OTEL_EXPORTER_OTLP_ENDPOINT}"
echo "running:  ${target[*]}"
echo

exec .venv/bin/opentelemetry-instrument .venv/bin/python "${target[@]}"
