# Reli Store (N+1 demo): how it works and how it runs on Azure

The N+1 demo app is called **Reli Store** in the UI and **ReliStoreService** in New Relic. It is a small Flask app that builds a customer report from Postgres in one of two ways. The default way issues one query per row, so the page is deliberately slow. The other way uses one joined query. The app exists to show that cost in the page, in a live query trace, and in New Relic.

Source: the project at `nplusone-demo/` (README.md, RUNBOOK.md, ARCHITECTURE.md, deploy/README.md and the code). The Azure details below come from the deploy scripts and config files.

---

## 1. What it does

- **Store page (`/`)**: ranks every customer by lifetime value. It is public. With the default settings it takes about 5 seconds, and the footer reports the query count (1,195).
- **Settings page (`/settings`)**: password-protected in the deployed version. It sets three values: fetch strategy (`n+1` or `efficient`), simulated database latency (0 to 100 ms), and how many customers are listed. It also runs a **query trace**, which draws one mark per database round trip as it happens.

The report is the same either way. Both strategies total **$798,339.54**, so the slow one is correct but wasteful.

---

## 2. Data

Three tables in one database, `nplusone_demo`:

```
customers        200 rows
  └─ orders          994 rows         customer_id → customers.id
       └─ order_items  2,982 rows     order_id    → orders.id
```

- `seed.py` builds the schema and data with a fixed random seed (`random.seed(42)`), so the data is the same on every run.
- `seed.py` is **destructive**: it runs `DROP TABLE IF EXISTS` on all three tables.
- The app never writes to the database. Only `seed.py` runs DDL or inserts.
- There are indexes on `orders.customer_id` and `order_items.order_id`. The slow path is slow because of round trips, not missing indexes. Each of its queries is fast on its own.

---

## 3. The two query strategies (`report.py`)

| strategy | queries for one report | how |
|---|---|---|
| `n+1` | **1,195** | 1 query for customers, 200 for orders (one per customer), 994 for items (one per order) |
| `efficient` | **1** | one `LEFT JOIN` query with a `GROUP BY` |

Every query goes through a `Runner`. The runner can sleep first to simulate network distance to the database. It also records the duration, row count, parameters and hierarchy level of each query, and can pass each record to a callback. The server streams those records to the browser, and the CLI can print them.

---

## 4. The code

| file | role |
|---|---|
| `server.py` | Flask app: pages, settings (in memory, behind a lock), `/api/report` (blocking JSON) and `/api/run` (Server-Sent Events, one event per query) |
| `report.py` | both query strategies and the `Runner` |
| `db.py` | connection string, from `DEMO_DSN` (default `postgresql://localhost:5432/nplusone_demo`); driver is psycopg 3 |
| `telemetry.py` | a `build_report` span with custom attributes, and three metrics |
| `seed.py` | schema and sample data |
| `app.py` | the same report from the command line |
| `run.sh`, `otel_launch.py` | start the app under the OpenTelemetry agent |
| `static/` | plain HTML, CSS and JavaScript. No build step. Settings page draws the query trace on a `<canvas>`. |

HTTP routes: `GET /`, `GET /settings`, `GET /api/schema`, `GET`/`POST /api/settings`, `GET /api/report`, `GET /api/run`.

Settings are clamped on save: latency to 0 to 100 ms, and customers listed to 5 to 200. Because they live in a module-level dict, a restart resets them to the defaults: `n+1`, 2 ms, 100 rows.

---

## 5. Observability (New Relic)

- The app runs under the **OpenTelemetry Python agent** (`opentelemetry-instrument`). It needs no code changes for HTTP and database tracing. A trace shows one HTTP span with 1,195 child `SELECT` spans for the per-row strategy, and one `SELECT` span for the joined one.
- `telemetry.py` adds the `build_report` span with attributes such as `reli.strategy`, `reli.query_count` and `reli.queries_per_customer`. It also records the metrics `reli.report.queries`, `reli.report.duration` and `reli.db.round_trips`. The metric names are the ones to alert on.
- Two settings matter. `OTEL_SEMCONV_STABILITY_OPT_IN=http` makes the HTTP metrics use the names New Relic's OpenTelemetry charts read. `opentelemetry-instrumentation-system-metrics` must be installed separately for CPU and memory metrics.
- The browser agent is on the store page only. The deferred `fetch` is intentional: the browser agent does not record a fetch that starts before the page finishes loading.

Useful NRQL:

```sql
SELECT average(reli.query_count), average(reli.elapsed_ms)
FROM Span WHERE name = 'build_report' FACET reli.strategy SINCE 1 hour ago
```

---

## 6. Running it locally

Local setup uses Homebrew Postgres 14 (no password, `trust` auth) and a Python 3.14 virtualenv.

1. `brew services start postgresql@14`
2. `createdb nplusone_demo` (if needed), then `.venv/bin/python seed.py`
3. `.venv/bin/pip install -r requirements.txt` and `.venv/bin/opentelemetry-bootstrap -a install`
4. `cp .env.example .env`, then put your New Relic license key in `OTEL_EXPORTER_OTLP_HEADERS` in `.env`. Keep `.env` out of version control.
5. `./run.sh`, then open http://127.0.0.1:5001

To run without telemetry, use `.venv/bin/python server.py`.

RUNBOOK.md has the full checklist and troubleshooting.

---

## 7. How it was put on Azure

The deployed version is three Docker containers on one Ubuntu VM. Caddy is the only public entry point and serves HTTPS.

```
internet
   │ :443 (HTTPS), :80 (redirect and ACME challenge)
   ▼
caddy      caddy:2-alpine. TLS, basic auth on admin paths, SSE passthrough
   │ :5001 (internal only)
   ▼
app        python:3.12-slim. gunicorn (1 worker, 16 threads, 300 s timeout)
   │          under opentelemetry-instrument
   │ :5432 (internal only)
   ▼
postgres   postgres:14, generated password, named volume
```

Only ports 80 and 443 are open to the internet. Postgres and the app are reachable only on the Docker network.

### Scripts (in `deploy/`)

| script | what it does |
|---|---|
| `provision-azure.sh` | Creates resource group `reli-store-demo` in `eastus`, plus an Ubuntu 22.04 `Standard_B2s` VM named `reli-store` (32 GB disk, Docker installed by `cloud-init.yaml`). Restricts SSH to your current public IP and opens port 80. Asks for confirmation first. Cost is roughly $0.05/hour, or about $35/month if left running. Writes connection details to `deploy/.vm`. |
| `deploy.sh` | Unlocks your SSH key once. Reads the New Relic key from the local `.env`. Generates Postgres and admin passwords into `deploy/.env.secrets` (gitignored). Syncs the project to `~/reli-store` with rsync, excluding secrets and `.venv`. Bcrypt-hashes the admin password on the VM using the Caddy image. Writes `deploy/.env` on the VM at mode 600. Runs `docker compose up -d --build`, then polls the site until it returns 200. Re-run it any time to push changes; the database volume is kept. |
| `tear-down.sh` | Deletes the whole resource group after you type its name to confirm. This is irreversible. |

### Steps

1. Log in to Azure: `az login --scope https://management.core.windows.net//.default`
2. `cd deploy && ./provision-azure.sh`
3. `./deploy.sh`
4. Turn on HTTPS (see below).

### Turning on HTTPS

A new VM starts on plain HTTP. Let's Encrypt will not issue a certificate for a bare IP address, so the VM needs a DNS name:

1. Give the public IP a DNS label, for example `reli-store-demo`. Azure makes it `reli-store-demo.eastus.cloudapp.azure.com`.
2. Add an NSG rule to open port 443.
3. Set `VM_FQDN` in `deploy/.vm` to that name, then re-run `./deploy.sh`.

With `VM_FQDN` set, the Caddyfile uses the hostname as its site address. Caddy then gets and renews the Let's Encrypt certificate itself and redirects HTTP to HTTPS. Without it, the site serves plain HTTP on the IP.

To confirm it worked:

```bash
curl -s -o /dev/null -w "https %{http_code}\n" https://<your-fqdn>/
curl -s -o /dev/null -w "http  %{http_code} → %{redirect_url}\n" http://<your-fqdn>/
```

Expect `https 200` and `http 308` redirecting to HTTPS.

### Access control

| path | access |
|---|---|
| `/`, `/static/*`, `/api/report`, `/api/schema` | public |
| `/settings`, `/api/settings`, `/api/run` | basic auth (username `admin`; password in `deploy/.env.secrets`) |

`/api/run` has `flush_interval -1` in the Caddyfile. Without it Caddy buffers the event stream, and the trace appears all at once instead of one mark per query.

### What differs from local

| | local | Azure |
|---|---|---|
| Server | Flask dev server | gunicorn, 1 worker × 16 threads, 300 s timeout |
| Postgres | Homebrew, no password | container, generated password, not published |
| Python | 3.14 | 3.12 |
| Seeding | run `seed.py` yourself | `entrypoint.sh` seeds once, only if the tables are missing |
| `service.instance.id` | `123` | `azure-<ip>` |
| `deployment.environment` | not set | `demo` |

Two of these are deliberate and should not be "fixed". There is one gunicorn worker, because the settings dict would otherwise differ between workers. The timeout is 300 s, because at 100 ms latency a report takes about two minutes.

---

## 8. Gotchas from the deployment

- **A deploy resets the settings.** Restarting the app container puts the settings back to `n+1`, 2 ms, 100 rows. Set them again after deploying, using the settings API with the admin credentials.
- **Your egress IP can change.** On a Cloudflare WARP network the IP rotates, so SSH can be refused. The SSH rule was widened to a `/24` for this reason.
- **TLS inspection.** On a machine running WARP, the certificate looks like it came from Cloudflare Gateway, not Let's Encrypt. To see the real certificate, check from the VM.
- **Compose and bcrypt.** A bcrypt hash contains `$` characters. `deploy.sh` doubles them when writing `.env`, otherwise basic auth rejects every password.
- **Random passwords.** Use `openssl rand`, not `tr </dev/urandom | head`. The pipe fails under `pipefail` and kills the script silently.
- **SSH key passphrase.** `deploy.sh` unlocks the key once, so the six SSH connections in the script do not each prompt.

---

## 9. Security

- HTTPS with a Let's Encrypt certificate. The app runs as a non-root user (uid 10001).
- Postgres has a generated password and no published port.
- SSH is limited to your IP.
- **Not protected:** `/api/report` is public and expensive by design. Each request runs 1,195 queries. Nothing rate-limits it, so a few concurrent visitors can saturate a `Standard_B2s`.
- The admin password is shared and printed by `deploy.sh`. It is fine for a sandbox demo. Do not reuse it.

---

## 10. Teardown

```bash
cd deploy && ./tear-down.sh
```

This deletes the VM, its disk, the public IP and the demo database.

---

## 11. Notes on the sources

- The deploy README says the site is currently live at `reli-store-demo.eastus.cloudapp.azure.com`. I did not check it while writing this document.
- `docker-compose.yml` publishes UDP 443 for HTTP/3 as well as TCP 80 and 443. The architecture docs mention only 80 and 443.
- The local and deployed setups both use the New Relic license key from `.env`. The key is not reproduced in this document.
