# Reli Store application image.
#
# Build context is the project root, not this directory:
#   docker build -f deploy/Dockerfile ..
# docker-compose.yml already does that.
#
# Python 3.12 rather than the 3.14 used locally: every wheel this app needs has
# long-settled 3.12 builds, and nothing here uses a 3.13+ feature.

FROM python:3.12-slim

# libpq is not needed by psycopg-binary, but curl is, for the container healthcheck.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first, so edits to the app do not invalidate this layer.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt gunicorn \
 && opentelemetry-bootstrap -a install

COPY app.py db.py report.py server.py telemetry.py seed.py ./
COPY static/ ./static/
COPY deploy/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

# Run as a non-root user.
RUN useradd --create-home --uid 10001 reli && chown -R reli:reli /app
USER reli

EXPOSE 5001

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
