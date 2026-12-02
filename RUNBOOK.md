# Reli Store demo — runbook

Where every piece lives, what credentials it needs, and how to bring the whole
thing up for a demo.

This covers running the demo **locally on one Mac** — no container, no build step.

For putting it on a public URL, see **[deploy/README.md](deploy/README.md)**:
three scripts that create an Azure VM, push the app as Docker Compose behind a
reverse proxy, and tear it all down again.

For how the code itself works — schema, modules, front end — see
**[ARCHITECTURE.md](ARCHITECTURE.md)**.

---

## 1. Architecture

```
  browser  ──HTTP──▶  Flask (server.py)  ──TCP 5432──▶  Postgres 14
  :5001               127.0.0.1:5001                    nplusone_demo
     │                      │
     │                      └──OTLP/HTTPS──▶  New Relic
     │                                        otlp.nr-data.net
     │                                        service: ReliStoreService
     │
     └── fonts.googleapis.com  (Archivo, IBM Plex Mono)
```

Two pages, both served by Flask from `static/`:

| URL | What it is |
|-----|------------|
| `/` | The store report — top customers by lifetime value. Deliberately slow. |
| `/settings` | Admin controls (strategy, latency, row count) and the query trace. |

---

## 2. Where everything is stored

**Project root:** `/Users/rperum/Documents/ClaudeCode/nplusone-demo`

### Front end

| Item | Location |
|------|----------|
| Store report page | `static/index.html` + `static/store.js` |
| Settings / admin page | `static/settings.html` + `static/settings.js` |
| Shared helpers | `static/shared.js` |
| Stylesheet (both pages) | `static/app.css` |
| Served by | Flask, at `/static/...` |

Plain HTML, CSS and JavaScript. No npm, no bundler, no build — edit a file and
reload the browser.

**Typefaces load from Google Fonts over the internet.** If you demo offline the
pages still work but fall back to Helvetica. Nothing else needs outbound
connectivity except the New Relic exporter.

### Python service

| Item | Location / value |
|------|------------------|
| Web service | `server.py` (Flask 3.1.3) |
| Bind address | `127.0.0.1:5001` — localhost only, not reachable from the network |
| Report logic | `report.py` — both query strategies and the per-query timer |
| DB connection | `db.py` |
| Custom spans | `telemetry.py` |
| CLI version | `app.py` |
| Virtualenv | `.venv/` (Python 3.14.7, from Homebrew `python@3.14`) |
| Pinned deps | `requirements.txt` |
| Launchers | `run.sh` (shell), `otel_launch.py` (for the desktop preview pane) |

### Postgres

| Item | Location / value |
|------|------------------|
| Version | 14.20 (Homebrew) |
| Database | `nplusone_demo` |
| Host / port | `localhost:5432` |
| Data directory | `/opt/homebrew/var/postgresql@14` |
| Config file | `/opt/homebrew/var/postgresql@14/postgresql.conf` |
| Auth rules | `/opt/homebrew/var/postgresql@14/pg_hba.conf` |
| Log file | `/opt/homebrew/var/log/postgresql@14.log` |
| Binaries | `/opt/homebrew/opt/postgresql@14/bin` (keg-only, not on `PATH` by default) |
| Unix socket | `/tmp/.s.PGSQL.5432` |
| Service definition | `~/Library/LaunchAgents/sh.brew.postgresql@14.plist` |
| Listens on | `localhost` only |

Three tables, created and populated by `seed.py`:

```
customers     200 rows
  └─ orders          994 rows
       └─ order_items  2,982 rows
```

### Observability

| Item | Location / value |
|------|------------------|
| Instrumentation | OpenTelemetry Python agent (`opentelemetry-instrument`) |
| Service name | `ReliStoreService` |
| OTLP endpoint | `https://otlp.nr-data.net` (US); EU is `otlp.eu01.nr-data.net` |
| Config | `.env` (not committed) / `.env.example` (committed template) |
| SDK version | opentelemetry-sdk 1.44.0, distro 0.65b0 |

---

## 3. Credentials

There are only two, and one of them is "none".

### Postgres — no password

`pg_hba.conf` uses `trust` for every local connection:

```
local   all   all                  trust
host    all   all   127.0.0.1/32   trust
host    all   all   ::1/128        trust
```

| | |
|---|---|
| Role | `rperum` (superuser, and owner of `nplusone_demo`) |
| Password | none — `trust` means any local connection is accepted |
| Connection string | `postgresql://localhost:5432/nplusone_demo` |
| Override with | `DEMO_DSN` environment variable |

`trust` is the Homebrew default and fine for a local demo, but be aware it means
**any process running as any user on this Mac can connect as the superuser** with
no credential. Do not enable remote access while it is set this way.

If you want the app to be provably read-only during a demo, create a restricted
role and point `DEMO_DSN` at it — `seed.py` will then correctly fail:

```bash
psql nplusone_demo -c "CREATE ROLE reli_ro LOGIN PASSWORD 'readonly';
  GRANT CONNECT ON DATABASE nplusone_demo TO reli_ro;
  GRANT USAGE ON SCHEMA public TO reli_ro;
  GRANT SELECT ON ALL TABLES IN SCHEMA public TO reli_ro;"

export DEMO_DSN="postgresql://reli_ro:readonly@localhost:5432/nplusone_demo"
```

### New Relic — license key

The key is **not written in this document on purpose.** It lives in one place:

```
/Users/rperum/Documents/ClaudeCode/nplusone-demo/.env
```

in the line `export OTEL_EXPORTER_OTLP_HEADERS=api-key=...`. That file is listed
in `.gitignore`. `.env.example` is the committed template with a placeholder.

To read the current key:

```bash
grep OTEL_EXPORTER_OTLP_HEADERS .env
```

To rotate it: generate a new **ingest / license** key at one.newrelic.com →
API keys, replace the value in `.env`, and restart the service. Nothing caches it.

Keys look like 40 hex characters followed by `FFFFNRAL`. Treat one as a write
credential for your account's telemetry — anything holding it can send data as
`ReliStoreService`.

### No other secrets

No user accounts, no login page, no sessions, no cookies, no API tokens. The
settings page is unauthenticated: anyone who can reach `:5001` can change the
strategy and latency. That is acceptable only because the service binds to
`127.0.0.1`.

---

## 4. Start it for a demo

From a clean machine state, in order. Roughly two minutes.

### Step 1 — Postgres

```bash
brew services start postgresql@14
```

Confirm it is accepting connections:

```bash
pg_isready -h localhost -p 5432
```

Expect `localhost:5432 - accepting connections`.

### Step 2 — Data (first time only, or to reset)

```bash
cd /Users/rperum/Documents/ClaudeCode/nplusone-demo
createdb nplusone_demo                    # skip if it already exists
.venv/bin/python seed.py
```

Expect:

```
customers:      200
orders:         994
order_items:  2,982
```

`seed.py` **drops and recreates** the three tables every run. It is safe to
re-run against this demo database and must not be pointed anywhere else.

### Step 3 — Dependencies (first time only)

```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/opentelemetry-bootstrap -a install
```

If `.venv` does not exist yet:

```bash
python3 -m venv .venv
```

### Step 4 — New Relic config (first time only)

```bash
cp .env.example .env
# then edit .env and put your license key in OTEL_EXPORTER_OTLP_HEADERS
```

### Step 5 — Start the service

```bash
./run.sh
```

Expect:

```
service:  ReliStoreService
endpoint: https://otlp.nr-data.net
running:  server.py
 * Tip: There are .env files present. Install python-dotenv to use them.
 * Serving Flask app 'server'
 * Debug mode: off
```

The `python-dotenv` tip is Flask noticing `.env` and is safe to ignore —
`run.sh` has already loaded that file itself.

Then open **http://127.0.0.1:5001**.

To run without sending telemetry, skip `run.sh`:

```bash
.venv/bin/python server.py
```

---

## 5. Pre-demo checks

```bash
# Postgres up and holding the expected data
pg_isready -h localhost && psql -qtAX nplusone_demo -c "SELECT count(*) FROM customers"   # 200

# Service up, both pages served
curl -s -o /dev/null -w "store    %{http_code}\n" localhost:5001/
curl -s -o /dev/null -w "settings %{http_code}\n" localhost:5001/settings

# What the settings are right now
curl -s localhost:5001/api/settings

# New Relic is accepting the key (200 = good, 403 = key rejected)
source .env && curl -s -o /dev/null -w "otlp %{http_code}\n" \
  -X POST "$OTEL_EXPORTER_OTLP_ENDPOINT/v1/traces" \
  -H "Content-Type: application/x-protobuf" \
  -H "api-key: ${OTEL_EXPORTER_OTLP_HEADERS#api-key=}" --data-binary ''
```

A fresh service start gives `n+1` / 2 ms / 100 rows (the literal in `server.py`).
If someone has been experimenting, put it back to the values this runbook assumes
— 25 rows keeps the table short enough to project:

```bash
curl -s -X POST localhost:5001/api/settings -H 'Content-Type: application/json' \
  -d '{"strategy":"n+1","latency_ms":2,"top":25}'
# {"latency_ms":2.0,"max_latency_ms":100.0,"strategy":"n+1","top":25}
```

Worth doing every time: a leftover high latency is the most likely way for the
demo to look broken. At 35 ms the report page takes about 42 seconds.

---

## 6. Running the demo

1. **Open `/`.** It takes about 5 seconds. Let the audience watch the progress
   bar count up — the slowness is the point. The footer then says
   *"took 5.09 s to build, using 1,195 database queries."*
2. **Open `/settings` → Run trace.** 1,195 marks accumulate one per round trip.
   Hover any mark to show the SQL and its parameter.
3. **Switch to "One query total" → Run trace.** A single mark. The comparison
   bars appear: roughly 170× the wall-clock time for an identical report.
4. **Save the efficient strategy, go back to `/`.** The page is now instant.
5. **Show it in New Relic.** Search for `ReliStoreService` and open a trace of
   `/api/report` — one HTTP span fanning out into 1,195 `SELECT` spans. Then:

   ```sql
   SELECT average(reli.query_count), average(reli.elapsed_ms)
   FROM Span WHERE name = 'build_report' FACET reli.strategy SINCE 1 hour ago
   ```

**Optional flourish:** raise the latency slider toward 100 ms and read the
estimate it prints — *"1,195 queries × 100.0 ms ≈ 2.0 min."* Do not actually
save that before loading `/` unless you want a two-minute page load. Set it back
to 2 ms afterwards.

---

## 7. Stop and reset

```bash
# Stop the web service: Ctrl-C in its terminal, or
pkill -f "python server.py"

# Stop Postgres
brew services stop postgresql@14

# Rebuild the data from scratch
.venv/bin/python seed.py

# Remove the database entirely
dropdb nplusone_demo
```

Settings live in memory in `server.py`, so restarting the service returns them to
its built-in default of `n+1` / 2 ms / 100 rows. Nothing about the settings is
persisted to disk.

---

## 8. Troubleshooting

| Symptom | Cause and fix |
|---------|---------------|
| `database "rperum" does not exist` | You ran a bare `psql`. Name the database: `psql nplusone_demo`. |
| `connection refused` on 5432 | Postgres is not running. `brew services start postgresql@14`. |
| Report page shows "The report did not load" | Postgres went away mid-request. Check `/opt/homebrew/var/log/postgresql@14.log`. |
| `Port 5001 is in use` | An old instance is alive. `lsof -nP -iTCP:5001 -sTCP:LISTEN` then kill the PID. |
| Page loads but the wait feels endless | Someone saved a high latency. Reset via the `curl` in section 5. |
| No data in New Relic | Check the OTLP curl in section 5. 403 means the key is wrong; 200 means data was accepted and you are looking at the wrong account. |
| Traces appear but **metrics look missing** | Almost always `OTEL_SEMCONV_STABILITY_OPT_IN=http` absent from `.env`. Without it the agent emits the deprecated `http.server.duration` (ms) instead of `http.server.request.duration` (s), which the New Relic OTel charts read. See section 8.1. |
| No CPU / memory metrics | `opentelemetry-bootstrap` does not install them. `.venv/bin/pip install opentelemetry-instrumentation-system-metrics`. |
| Metrics missing on a short run | `OTEL_METRIC_EXPORT_INTERVAL` defaults to 60 s. `.env` sets 10 s; a run shorter than one interval sends nothing. |
| `relation "customers" does not exist` | Data was never seeded, or `dropdb` ran. Re-run `seed.py`. |
| Fonts look wrong | No internet; Google Fonts did not load. Cosmetic only. |
| `opentelemetry-instrument: not found` | Dependencies missing. Re-run step 3. |

### 8.1 Checking metrics end to end

Confirm what the agent is actually emitting, without involving New Relic:

```bash
cd /Users/rperum/Documents/ClaudeCode/nplusone-demo
set -a && source .env && set +a

# Free the port first — a lingering server makes this probe silently useless.
lsof -nP -iTCP:5001 -sTCP:LISTEN -t | xargs -r kill -9

OTEL_TRACES_EXPORTER=none OTEL_LOGS_EXPORTER=none \
OTEL_METRICS_EXPORTER=console OTEL_METRIC_EXPORT_INTERVAL=4000 \
  .venv/bin/opentelemetry-instrument .venv/bin/python server.py > /tmp/m.log 2>&1 &

sleep 5
curl -s -o /dev/null localhost:5001/api/report
sleep 6
pkill -f "opentelemetry-instrument"

grep -oE '"name": "(http|reli|process)[a-zA-Z_.]*"' /tmp/m.log | sort -u
```

Expect `http.server.request.duration` (**not** `http.server.duration`),
`reli.report.queries`, `reli.db.round_trips`, and a set of `process.*` names.

To confirm they leave the machine, watch the OTLP calls:

```bash
grep -oE 'POST /v1/[a-z]+ HTTP/1.1" [0-9]+' /tmp/real_export.log | sort | uniq -c
```

A healthy run shows 200s against `/v1/traces`, `/v1/metrics` and `/v1/logs`.

### Which account is the data in?

The license key determines the account, and it is not derivable from the key
itself. If `/v1/traces` returns 200 but you cannot find `ReliStoreService`, you
are looking in the wrong account. Check which account issued the key under
one.newrelic.com → API keys.

---

## 9. Facts worth stating plainly

- **The app never writes to Postgres.** Only `seed.py` does. Verified by
  comparing row counts *and* ID sequence positions before and after exercising
  every code path — sequences would advance even on a rolled-back insert.
- **`seed.py` is destructive**, not additive: `DROP TABLE IF EXISTS` on all three
  tables before recreating them.
- **Nothing is authenticated.** Safe only because Postgres and Flask both bind to
  localhost.
- **The slow path is not a bug.** `report.py` contains both strategies
  deliberately, and they produce identical output — $798,339.54 across 200
  customers either way.
