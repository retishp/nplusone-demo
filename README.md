# N+1 query demo

A Python app that reads a customer order report out of local Postgres the worst
possible way — one query per row, at every level of the hierarchy — plus a web
front end that draws each round trip as it happens.

| doc | covers |
|-----|--------|
| this file | the anti-pattern, measurements, OpenTelemetry setup |
| [ARCHITECTURE.md](ARCHITECTURE.md) | how the code works — database, Python, front end |
| [RUNBOOK.md](RUNBOOK.md) | running it locally: paths, credentials, demo script |
| [deploy/README.md](deploy/README.md) | putting it on a public HTTPS URL on Azure |

## Schema

```
customers  (200 rows)
  └─ orders  (994 rows)                 customer_id → customers.id
       └─ order_items  (2,982 rows)     order_id → orders.id
```

## The anti-pattern

`build_n_plus_one()` in [report.py](report.py) does:

| step | queries |
|------|---------|
| `SELECT` all customers | 1 |
| `SELECT` orders, once per customer | 200 |
| `SELECT` items, once per order | 994 |
| **total** | **1,195** |

`build_efficient()` produces a byte-identical report with **1** query using two
`LEFT JOIN`s and a `GROUP BY`. Both paths agree on the total — $798,339.54 — so
the slow one is correct, just wasteful.

## Setup

Postgres must be running:

```bash
brew services start postgresql@14
```

Create the database, install dependencies, load sample data:

```bash
createdb nplusone_demo
python3 -m venv .venv
.venv/bin/pip install "psycopg[binary]" flask
.venv/bin/python seed.py
```

`seed.py` is idempotent — it drops and rebuilds the tables, with a fixed random
seed so the data is identical every run.

## The web front end

```bash
.venv/bin/python server.py
```

Then open <http://127.0.0.1:5001>. Two pages, branded as a fictional shop called
**Reli Store**.

### `/` — Top customers by lifetime value

The default page: a plain business report ranking every customer by what they
have spent. It is built with whatever the admin saved, so with the per-row
strategy the page genuinely takes seconds to appear — it shows a progress bar
with a running count rather than hiding the wait. The footer says how long the
page took and how many queries it cost, and links to Settings.

### `/settings` — admin

Three controls, saved to the server:

| setting | effect |
|---------|--------|
| Fetch strategy | per-row (N+1) or one joined query |
| Database latency | 0–100 ms simulated per query |
| Customers listed | how many rows the report page shows |

Below them, **Measure the difference** runs a trace without touching the saved
settings. It draws one mark per round trip as the events arrive over SSE — 1,195
hairlines accumulating across several seconds, against a single mark for the
joined query. Mark height encodes depth in the hierarchy; hover any mark for its
SQL, parameters, row count, and timing. Both strategies stay on screen once run,
sharing one time axis.

Settings live in memory in `server.py`, so they reset when you restart it. The
defaults are the per-row strategy at 2 ms — the interesting case.

## OpenTelemetry → New Relic

The app runs under the [OpenTelemetry Python agent](https://github.com/newrelic/newrelic-opentelemetry-examples/tree/main/getting-started-guides/python),
which needs no code changes: it patches Flask and psycopg at import time.

```bash
cp .env.example .env     # then add your New Relic license key
.venv/bin/pip install -r requirements.txt
.venv/bin/opentelemetry-bootstrap -a install
./run.sh
```

`run.sh` sources `.env` and execs `opentelemetry-instrument`. To trace a command
line run instead:

```bash
./run.sh app.py --latency-ms 2
```

### Why this demo is worth tracing

Auto-instrumentation produces a span per HTTP request and **a span per query**, so
the anti-pattern becomes a shape you can see rather than a number you have to
trust. One request to `/api/report` yields:

| strategy | spans in the trace |
|----------|--------------------|
| one query per row | 1 Flask + 1 `build_report` + **1,195** `SELECT` |
| one query total | 1 Flask + 1 `build_report` + **1** `SELECT` |

Verified locally with the console exporter: 1,195 `SELECT` spans, each carrying
`db.statement` and `db.system=postgresql`.

### Metrics

Three families, all from the agent:

| metric | source |
|--------|--------|
| `http.server.request.duration`, `http.server.active_requests` | Flask instrumentation |
| `process.*`, `system.*`, `cpython.gc.*` | `opentelemetry-instrumentation-system-metrics` |
| `reli.report.queries`, `reli.report.duration`, `reli.db.round_trips` | [telemetry.py](telemetry.py) |

Two settings matter, and both are easy to miss:

**`OTEL_SEMCONV_STABILITY_OPT_IN=http`** — without it the agent emits the
*deprecated* HTTP metric names, which New Relic's OpenTelemetry golden metrics do
not read:

| | without the opt-in | with it |
|---|---|---|
| metric | `http.server.duration` | `http.server.request.duration` |
| unit | `ms` | `s` |
| attributes | `http.method`, `http.status_code` | `http.request.method`, `http.response.status_code`, `http.route` |

Metrics *are* being exported either way — they are just under names nothing is
looking for. Use `http/dup` to emit both during a migration.

**`opentelemetry-bootstrap` does not install system metrics.** Process CPU,
memory, GC and thread counts need the package installed explicitly:

```bash
.venv/bin/pip install opentelemetry-instrumentation-system-metrics
```

Also worth knowing: `OTEL_METRIC_EXPORT_INTERVAL` defaults to **60 s**, so a short
demo run can end before a single metric batch is sent. `.env` sets it to 10 s.

There are no database metrics — the psycopg instrumentation emits spans only.
`reli.db.round_trips` fills that gap.

### App metrics you can alert on

A span attribute cannot be alerted on across a fleet, so the query count is
recorded as an instrument too, dimensioned by strategy:

```sql
SELECT average(reli.report.queries) FROM Metric
FACET reli.strategy TIMESERIES SINCE 1 hour ago
```

Measured: **1,195** for the per-row strategy against **1** for the joined query,
with `reli.report.duration` at 3.24 s against 0.02 s. `reli.report.queries` is a
histogram with explicit buckets, because the default boundaries put every
interesting value in the same bucket.

### Custom attributes

The agent cannot know *which* strategy produced a trace, so
[telemetry.py](telemetry.py) wraps each build in a `build_report` span:

| attribute | example |
|-----------|---------|
| `reli.strategy` | `n+1` / `efficient` |
| `reli.query_count` | `1195` |
| `reli.queries_per_customer` | `5.975` vs `0.005` |
| `reli.elapsed_ms` | `5383.0` |
| `reli.query_time_ms` | `1565.0` |
| `reli.simulated_latency_ms` | `2.0` |
| `reli.customers`, `reli.orders` | `200`, `994` |

`reli.queries_per_customer` is the one to alert on — a healthy fetch keeps it
flat as the table grows, and N+1 does not.

Useful queries once data is flowing:

```sql
SELECT average(reli.query_count), average(reli.elapsed_ms)
FROM Span WHERE name = 'build_report' FACET reli.strategy SINCE 1 hour ago
```

```sql
SELECT count(*) FROM Span
WHERE service.name = 'ReliStoreService' AND db.system = 'postgresql'
FACET db.statement SINCE 1 hour ago
```

Everything in `telemetry.py` uses only the OpenTelemetry **API**. Run without the
agent and there is no SDK to record into, so the calls become no-ops and the app
behaves exactly as before.

### Notes

- If metrics look absent in New Relic, check `OTEL_SEMCONV_STABILITY_OPT_IN` first.
  The data is almost certainly arriving under the deprecated names.
- `OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED` is set as specified, but the
  SDK now warns that it is deprecated in favour of the
  `opentelemetry-instrumentation-logging` package — which `opentelemetry-bootstrap`
  already installed. The variable still works; the warning is harmless.
- The reference guide pins OpenTelemetry 1.24.0 / 0.45b0. Those do not build on
  Python 3.14, so [requirements.txt](requirements.txt) uses 1.44.0 / 0.65b0.
- `.env` holds a real license key and is in `.gitignore`. `.env.example` is the
  committed copy with a placeholder.

## The command line

```bash
.venv/bin/python app.py
```

Options:

- `--mode efficient` — the single-query version
- `--latency-ms N` — simulate a remote database, N ms per query
- `--verbose` — print every query as it runs
- `--top N` — how many customers to show

## Measured results

On localhost a round trip costs ~0.1 ms, so 1,195 of them only add up to ~0.14 s
— the loopback interface hides most of the damage:

| mode | queries | elapsed |
|------|---------|---------|
| `n+1` | 1,195 | 0.135s |
| `efficient` | 1 | 0.008s |

Add 2 ms of latency — realistic for a managed database in the same region — and
the round trips become the entire runtime:

```bash
.venv/bin/python app.py --latency-ms 2
.venv/bin/python app.py --mode efficient --latency-ms 2
```

| mode | queries | elapsed |
|------|---------|---------|
| `n+1` | 1,195 | 5.425s |
| `efficient` | 1 | 0.030s |

Roughly 180×, and it scales with row count rather than with the size of the
answer: every new customer adds a query, and every new order adds another.

### A caveat on "Query time"

That figure is wall-clock time around `execute()` + `fetchall()`, measured
outside the simulated-latency `sleep()`. It is only a clean reading of database
work when `--latency-ms` is 0:

| latency | elapsed | query time |
|---------|---------|------------|
| 0 ms | 0.137s | 0.130s |
| 0.5 ms | 1.637s | 0.781s |
| 2 ms | 4.884s | 1.753s |

Real database work does not grow when you sleep before it. Each `sleep()`
deschedules the thread, and the cost of being woken up again lands inside the
next `execute()` call — so with the simulator on, "Query time" measures
scheduler wakeup as much as Postgres.

Use the 0 ms row as the true cost of the queries (~0.13 s of actual database
work for all 1,195). The **Elapsed** and **Queries** figures are sound at every
latency setting, and they are the ones the demo is about.

## Watching the queries hit the database

```bash
psql nplusone_demo -c "ALTER DATABASE nplusone_demo SET log_statement = 'all'"
brew services restart postgresql@14
tail -f /opt/homebrew/var/log/postgresql@14.log
```

Turn it back off with `SET log_statement = 'none'` — it is noisy.

## Files

| file | role |
|------|------|
| [db.py](db.py) | connection settings (`DEMO_DSN` overrides) |
| [seed.py](seed.py) | schema + sample data |
| [report.py](report.py) | both report builders, and the `Runner` that times each query |
| [app.py](app.py) | command line |
| [server.py](server.py) | Flask app: pages, settings store, SSE endpoint |
| [telemetry.py](telemetry.py) | the `build_report` span and its custom attributes |
| [run.sh](run.sh) | starts either target under the OpenTelemetry agent |
| [otel_launch.py](otel_launch.py) | same, for launchers that cannot set env vars |
| [static/index.html](static/index.html) + [store.js](static/store.js) | the report page |
| [static/settings.html](static/settings.html) + [settings.js](static/settings.js) | admin page and query trace |
| [static/shared.js](static/shared.js) | formatters and settings helpers used by both |
| [static/app.css](static/app.css) | one stylesheet, shared tokens |

### HTTP API

| route | purpose |
|-------|---------|
| `GET /api/schema` | row counts per table |
| `GET /api/settings` | current admin settings |
| `POST /api/settings` | update them (validated and clamped) |
| `GET /api/report` | run a report with the saved settings — blocking JSON |
| `GET /api/run` | run with explicit settings, streaming one event per query |
