# How Reli Store works

A deliberately slow web app. It renders a customer report two ways — one query
per row, or a single joined query — so the cost of the N+1 pattern is visible in
the page, in a live query trace, and in New Relic.

## Contents

1. [Shape of the thing](#1-shape-of-the-thing)
2. [Postgres](#2-postgres) — tables, indexes, seeding
3. [The Python service](#3-the-python-service) — connection, query strategies, routes, telemetry
4. [The front end](#4-the-front-end) — pages, the canvas trace, styling
5. [Request walkthrough](#5-request-walkthrough)
6. **[Deployment — pushing to Azure and enabling HTTPS](#6-deployment--pushing-to-azure-and-enabling-https)**
7. [Known behaviour, so it isn't mistaken for a bug](#7-known-behaviour-so-it-isnt-mistaken-for-a-bug)

Related: [RUNBOOK.md](RUNBOOK.md) for running it locally,
[deploy/README.md](deploy/README.md) for deployment troubleshooting and gotchas,
[README.md](README.md) for the OpenTelemetry setup.

---

## 1. Shape of the thing

```
  browser                      Flask (server.py)              Postgres
  ───────                      ─────────────────              ────────
  index.html   ──GET /──────▶  send_from_directory
  store.js     ──GET /api/report──▶ execute()
                                 └─ report.py builders ──SQL──▶ 3 tables
                                      └─ Runner (times each query)
  settings.html
  settings.js  ──GET /api/run──▶ SSE, one event per query
               ──POST /api/settings──▶ in-memory dict
                                 │
                                 └── telemetry.py ──OTLP──▶ New Relic
```

Four moving parts, no framework beyond Flask, no build step for the front end.

| layer | files | lines |
|-------|-------|-------|
| Data | [seed.py](seed.py) | 136 |
| Query strategies | [report.py](report.py) | 205 |
| HTTP service | [server.py](server.py), [db.py](db.py) | 223 |
| CLI | [app.py](app.py) | 82 |
| Telemetry | [telemetry.py](telemetry.py), [otel_launch.py](otel_launch.py) | 168 |
| Front end | `static/` | 1,486 |

---

## 2. Postgres

One database, `nplusone_demo`, three tables in a two-level hierarchy. This is
the real schema, read back from the running database.

```
customers (200 rows)
  └── orders (994 rows)              customer_id → customers.id
        └── order_items (2,982 rows) order_id    → orders.id
```

### customers

| column | type | notes |
|--------|------|-------|
| `id` | `integer` | PK, `nextval('customers_id_seq')` |
| `name` | `text` | not null |
| `email` | `text` | not null |
| `city` | `text` | not null |
| `signed_up` | `date` | not null, default `CURRENT_DATE` |

### orders

| column | type | notes |
|--------|------|-------|
| `id` | `integer` | PK |
| `customer_id` | `integer` | not null, FK → `customers(id)` |
| `placed_at` | `timestamp` | not null |
| `status` | `text` | not null — `pending` / `shipped` / `delivered` / `returned` |

### order_items

| column | type | notes |
|--------|------|-------|
| `id` | `integer` | PK |
| `order_id` | `integer` | not null, FK → `orders(id)` |
| `product` | `text` | not null |
| `quantity` | `integer` | not null |
| `unit_price` | `numeric(10,2)` | not null |

### Indexes

```sql
customers_pkey                  UNIQUE btree (id)
orders_pkey                     UNIQUE btree (id)
order_items_pkey                UNIQUE btree (id)
idx_orders_customer_id          btree (customer_id)
idx_order_items_order_id        btree (order_id)
```

The two non-primary indexes matter: **the slow path is slow because of round
trips, not missing indexes.** Each of its 1,195 queries is individually fast
(~0.37 ms). Without the indexes the demo would conflate two different problems.

### Seeding

[seed.py](seed.py) builds the schema and loads data with `random.seed(42)`, so the
dataset is identical every run — the report always totals **$798,339.54**.

It is **destructive, not additive**: it opens with `DROP TABLE IF EXISTS` on all
three tables. Safe to re-run against this demo database, and must not be pointed
anywhere else.

Row counts come from the generator's ranges: 200 customers, 2–8 orders each,
1–5 distinct items per order.

### The app never writes

Only `seed.py` issues DDL or `INSERT`. Everything else is `SELECT`. Verified by
comparing row counts *and* ID sequence positions before and after exercising
every code path — a rolled-back insert would still advance a sequence, and none
moved.

Read-only by behaviour, not by permission: locally the app connects as the table
owner. To enforce it, create a restricted role and point `DEMO_DSN` at it.

---

## 3. The Python service

### db.py — connection

Fourteen lines. One DSN, overridable:

```python
DSN = os.environ.get("DEMO_DSN", "postgresql://localhost:5432/nplusone_demo")
```

Locally that resolves to Homebrew Postgres with `trust` auth. In the container,
compose sets `DEMO_DSN` to the password-authenticated service on the Docker
network. Driver is **psycopg 3**.

### report.py — the two strategies

The heart of the demo. Four SQL constants and two builders that produce
**byte-identical output**.

**`build_n_plus_one(run)`** — walks the hierarchy row by row:

```
1   query   SELECT id, name, email, city FROM customers ORDER BY id
200 queries SELECT … FROM orders WHERE customer_id = %s        (one per customer)
994 queries SELECT … FROM order_items WHERE order_id = %s      (one per order)
─────────
1,195 queries
```

**`build_efficient(run)`** — one query, assembled in memory:

```sql
SELECT c.id, c.name, c.email, c.city,
       o.id, o.placed_at, o.status,
       COUNT(oi.id) AS item_count,
       COALESCE(SUM(oi.quantity * oi.unit_price), 0) AS order_total
FROM customers c
LEFT JOIN orders o       ON o.customer_id = c.id
LEFT JOIN order_items oi ON oi.order_id = o.id
GROUP BY c.id, c.name, c.email, c.city, o.id, o.placed_at, o.status
ORDER BY c.id, o.placed_at DESC
```

`BUILDERS = {"n+1": …, "efficient": …}` is how callers select one.

Both go through **`Runner`**, which is what makes the cost observable. Every
query passes through `Runner.__call__`, which:

- optionally `sleep()`s first, simulating network distance to the database
- records the offset from run start, the duration, the row count, the bound
  parameters, and a **level** (1 = customers, 2 = orders, 3 = order_items)
- hands the record to an optional `on_query` callback — this is what the SSE
  endpoint streams and the CLI's `--verbose` prints

`Runner.stats()` returns `queries`, `elapsed_ms`, `per_query_ms`, `db_time_ms`
and `latency_ms`.

> **Caveat on `db_time_ms`.** It is wall-clock time around `execute()` +
> `fetchall()`, measured outside the simulated-latency `sleep()`. It is only a
> clean reading of database work when latency is 0 (0.130 s for all 1,195
> queries). With the simulator on it inflates — 1.75 s at 2 ms latency — because
> each `sleep()` deschedules the thread and the cost of being woken lands inside
> the next `execute()`. Real database work does not grow when you sleep before
> it. Use `queries` and `elapsed_ms`; treat `db_time_ms` as indicative only.

Helpers: `serializable()` strips `Decimal` so the report survives `json.dumps`,
and `totals()` returns customer/order counts and the summed value.

### server.py — Flask

Six routes.

| route | purpose |
|-------|---------|
| `GET /` | serves `static/index.html` |
| `GET /settings` | serves `static/settings.html` |
| `GET /api/schema` | row counts per table |
| `GET /api/settings` | current admin settings + `max_latency_ms` |
| `POST /api/settings` | update them — validated and clamped |
| `GET /api/report` | run a report with the saved settings (blocking JSON) |
| `GET /api/run` | run with explicit settings, streaming one event per query |

**Settings** are a module-level dict guarded by a `threading.Lock`:

```python
MAX_LATENCY_MS = 100.0
settings = {"strategy": "n+1", "latency_ms": 2.0, "top": 100}
```

In memory only — nothing is persisted, so restarting the process resets them.
That's why a deploy reverts your demo configuration. `POST` clamps latency to
0–100 ms and `top` to 5–200, and rejects unknown strategies with a 400.

`execute(strategy, latency_ms, on_query)` is the single path both report routes
share: it opens a span, builds the report, annotates the span and metrics, and
returns `(payload, error)` rather than raising.

**`/api/run` is Server-Sent Events.** The builder runs on a worker thread that
pushes query records into a `queue.Queue`; the request generator drains it and
yields:

| event | payload |
|-------|---------|
| `meta` | `{strategy, sql: {level → SQL text}}` — sent once, so the client can label marks without the stream repeating a SQL string 1,195 times |
| `query` | `{n, level, offset_ms, duration_ms, rows, params}` — one per round trip |
| `done` | `{stats, report, totals}` |
| `failed` | `{error}` |

A `threading.Thread` is used rather than async because psycopg 3 is used
synchronously here; OpenTelemetry's threading instrumentation propagates the
trace context across it.

### app.py — the CLI

The same builders without a browser:

```bash
.venv/bin/python app.py --mode efficient --latency-ms 2 --top 10 --verbose
```

Prints the ranked table and the same stats. Useful for measuring without the
server's overhead in the way.

### telemetry.py — manual spans and metrics

`opentelemetry-instrument` already produces a span per HTTP request (Flask) and a
span per query (psycopg), which is what makes N+1 a *shape* rather than a number:
one request fanning out into 1,195 child spans.

What the agent cannot know is which strategy produced them, so this module adds:

- a **`build_report` span** tagged with `reli.strategy`, `reli.query_count`,
  `reli.elapsed_ms`, `reli.queries_per_customer`, `reli.customers`, `reli.orders`
- three **metrics**, because you cannot alert on a span attribute across a fleet:

| instrument | type | note |
|------------|------|------|
| `reli.report.queries` | histogram | explicit buckets `[1,2,5,10,50,100,500,1000,2000,5000]` — the SDK defaults top out at 10000 and put both 1 and 1,195 in one bucket |
| `reli.report.duration` | histogram | seconds |
| `reli.db.round_trips` | counter | total, by strategy |

Everything here uses only the OpenTelemetry **API**. Without the agent there is
no SDK configured, spans are non-recording and instruments discard measurements,
so the app runs uninstrumented unchanged.

### otel_launch.py

Loads `.env` into the environment and `exec`s `opentelemetry-instrument`. Exists
because the agent must be configured before the interpreter imports the app, and
some launchers can only run a command — it keeps the license key in `.env` rather
than in a committed config. `run.sh` is the same thing in shell and is the better
choice interactively.

> One trap: `opentelemetry-instrument` sets `PYTHONPATH` and then **execs** the
> target, so `ps` shows a plain `python server.py`. You cannot tell an
> instrumented process from an uninstrumented one by its command line. Check
> `PYTHONPATH` in its environment instead.

---

## 4. The front end

Plain HTML, CSS and JavaScript served by Flask from `static/`. No npm, no
bundler — edit a file and reload.

| file | role |
|------|------|
| [static/index.html](static/index.html) | the store report page |
| [static/store.js](static/store.js) | fetches and renders it |
| [static/settings.html](static/settings.html) | admin page |
| [static/settings.js](static/settings.js) | controls + the canvas query trace |
| [static/shared.js](static/shared.js) | formatters and settings helpers |
| [static/app.css](static/app.css) | one stylesheet, shared tokens |

### shared.js

`$`/`$$` selector helpers, `Intl` formatters, `dur()` / `durParts()` for
human-readable times (ms → s → min), `plural()`, `getSettings()` /
`putSettings()`, `loadSchema()`, and `lastOrder()`.

### The store page

Four summary figures, then customers ranked by lifetime value with rank, name,
email, city, order count, last order date and value.

It is honest about the wait rather than hiding it: a sweeping progress bar and a
live counter ("Building the report… 3.2 s so far"), then a footer stating the
cost — *"This page took 5.09 s to build, using 1,195 database queries."* — with a
hint that adapts to the current strategy.

**The request is deliberately deferred to after the `load` event:**

```js
if (document.readyState === "complete") setTimeout(loadReport, 0);
else window.addEventListener("load", () => setTimeout(loadReport, 0));
```

This is not a performance tweak. A fetch issued *while the document is still
loading* is never reported as an `AjaxRequest` by the New Relic browser agent,
and therefore never produces a browser distributed trace — regardless of how long
it takes or when the agent harvests. Measured, holding duration constant:

| fetch origin | duration | `AjaxRequest` captured |
|--------------|----------|------------------------|
| console, post-load | 0.23 s | ✅ |
| page's own, load-time | 0.48 s | ❌ |
| page's own, load-time | 13.4 s | ❌ |
| page's own, **deferred to after `load`** | 13.4 s | ✅ |

The agent had already wrapped `window.fetch` in every case (agent script finished
at 69 ms, fetch started at 243 ms), so this is about *when the request starts*,
not whether it is instrumented. Don't move this back inline.

### The settings page

Three server-persisted controls — fetch strategy, database latency (0–100 ms with
`datalist` tick marks), and customers listed. The slider's `max` comes from the
server's `max_latency_ms` rather than being hardcoded, so the ceiling has one
source of truth.

Because 100 ms latency means a two-minute page, the slider states the consequence
as you drag it: *"1,195 queries × 100.0 ms ≈ 2.0 min of latency alone on the
report page"* — computed from live row counts and the selected strategy, turning
red past 30 s.

### The query trace

The centrepiece, on `<canvas>` because 1,195 DOM nodes would not do.

Two lanes share one time axis — one per strategy — so they are directly
comparable. Each round trip is a 1px vertical mark at the moment it was issued.
Mark height encodes depth in the hierarchy:

```js
const DEPTH = { 1: 1.0, 2: 0.62, 3: 0.38 };   // customers, orders, order_items
const ALPHA = { 1: 1.0, 2: 0.8,  3: 0.55 };
```

Marks accumulate live as SSE events arrive, batched through
`requestAnimationFrame`. Hovering uses a binary search over the (time-ordered)
query array to find the nearest mark and shows its SQL, bound parameter, row
count and timing. A single query would be invisible as a hairline, so it is drawn
to scale as a filled bar instead.

Below it, a readout of queries / elapsed / query time / per query, and comparison
bars with the ratio spelled out.

Layout adapts: the 132px label gutter shrinks to 76px below 560px wide with
shortened lane tags, and the axis drops from 5 ticks to 2 so labels don't collide.

### Styling

One stylesheet, CSS custom properties, light and dark via
`prefers-color-scheme`. The two series colours were chosen computationally rather
than by eye — validated for colour-vision-deficiency separation against each
surface:

| role | light (`#EEF1F4`) | dark (`#131A21`) |
|------|-------------------|------------------|
| per-row strategy | `#B4341F` | `#D9573C` |
| single query | `#00806B` | `#10A98C` |

Deutan separation ΔE 10.1 / 10.3, above the 8.0 floor. Dark mode has its own
steps, not a flipped light palette. The per-row comparison bar also carries a
diagonal hatch, so identity survives where hue doesn't.

> One CSS trap worth knowing: author `display` rules beat the UA's `[hidden]`
> rule, so elements toggled with the `hidden` attribute kept their boxes. Settled
> once with `[hidden] { display: none !important; }` near the top.

### Browser monitoring

`index.html` carries the New Relic browser snippet (Pro+SPA loader) in `<head>`.
`settings.html` does **not** — that page and its SSE calls are invisible to
Browser monitoring.

> **LCP reads 0 until someone clicks.** The agent only flushes
> `largestContentfulPaint` after the first user interaction — a real visibility
> change was not enough in testing. The browser had a perfectly good LCP of
> 692 ms (the lede `<p>`, 25,886 px²) that New Relic never received, and the UI
> renders that absence as 0. Since this is a read-only report nobody clicks, it
> stays 0. A Synthetics scripted browser monitor that loads the page *and clicks*
> fixes both this and the lack of ambient traffic.

---

## 5. Request walkthrough

What happens on one load of the store page, with the per-row strategy at 2 ms:

1. `GET /` → Flask serves `index.html`. The NR snippet runs, agent loads (~69 ms).
2. `store.js` parses, starts the elapsed-time ticker, and waits for `load`.
3. After `load`, `fetch('/api/report')`. The browser agent injects `traceparent`.
4. Flask's OTel instrumentation reads `traceparent` and makes the request span a
   **child of the browser span** — so the trace spans front end and back end.
5. `execute()` opens `build_report`, then `build_n_plus_one(run)`.
6. `Runner` issues 1,195 queries. psycopg instrumentation emits a span each.
   ~5 seconds elapse, mostly `sleep()`.
7. `annotate_report()` tags the span and records the three metrics.
8. JSON comes back; `store.js` fills figures, table and footer.
9. OTel exports spans, metrics and logs to New Relic over OTLP/HTTP.
10. The browser agent harvests the `AjaxRequest` with its trace ID.

The result in New Relic: one browser span → one HTTP span → 1,195 `SELECT`
spans, with `reli.queries_per_customer` at **5.975** against **0.005** for the
efficient strategy.

---

## 6. Deployment — pushing to Azure and enabling HTTPS

Locally the app is a Flask dev server talking to Homebrew Postgres. Deployed, it
is three containers on one Ubuntu VM behind a TLS-terminating reverse proxy.

### Deployed topology

```
        internet
           │  :443 (HTTPS)   :80 (308 redirect + ACME challenge)
           ▼
   ┌──────────────┐
   │    caddy     │  caddy:2-alpine — TLS, basic auth on /settings, SSE passthrough
   └──────┬───────┘
          │ :5001  (expose only — never published to the host)
   ┌──────▼───────┐
   │     app      │  python:3.12-slim, gunicorn + opentelemetry-instrument
   │              │  1 worker × 16 threads, 300 s timeout, runs as uid 10001
   └──────┬───────┘
          │ :5432  (compose network only)
   ┌──────▼───────┐
   │   postgres   │  postgres:14, generated password, named volume `pgdata`
   └──────────────┘
```

Only 80 and 443 are published. Postgres and the app are unreachable from the
internet. Defined in [deploy/docker-compose.yml](deploy/docker-compose.yml),
[deploy/Dockerfile](deploy/Dockerfile) and [deploy/Caddyfile](deploy/Caddyfile).

### Push it

```bash
cd deploy
./provision-azure.sh     # resource group, VM, NSG, public IP   (~4 min)
./deploy.sh              # sync, build, start, health-check      (~5 min first run)
```

`provision-azure.sh` creates resource group `reli-store-demo` with an Ubuntu
22.04 `Standard_B2s` named `reli-store`, Docker preinstalled via
[deploy/cloud-init.yaml](deploy/cloud-init.yaml). It asks for confirmation before
creating anything billable (~$0.05/hour) and writes connection details to
`deploy/.vm`.

`deploy.sh` unlocks your SSH key once if it has a passphrase, reads the New Relic
key from `../.env`, generates the Postgres and admin passwords into
`deploy/.env.secrets`, rsyncs the project to `~/reli-store`, bcrypt-hashes the
admin password using the Caddy image on the VM, writes `deploy/.env` there at
mode 600, then `docker compose up -d --build` and polls until the site answers.

Re-run `./deploy.sh` any time to push changes. The Postgres volume is untouched,
so data survives; only the app image is rebuilt.

Targeting a VM you already have — skip provisioning:

```bash
export VM_USER=azureuser VM_IP=1.2.3.4
export VM_FQDN=your.host.name      # omit for plain HTTP
./deploy.sh
```

### Enable HTTPS

A fresh VM starts on plain HTTP, because `provision-azure.sh` does not assign a
DNS name and **Let's Encrypt cannot issue a certificate for a bare IP address**.
Azure gives every public IP a free `<label>.<region>.cloudapp.azure.com` name,
which Let's Encrypt *will* issue for. Three steps:

**1. Assign the DNS name**

```bash
source deploy/.vm
PIP=$(az network public-ip list -g "$RG" --query "[0].name" -o tsv)
az network public-ip update -g "$RG" --name "$PIP" --dns-name reli-store-demo
az network public-ip show  -g "$RG" --name "$PIP" --query dnsSettings.fqdn -o tsv
# → reli-store-demo.eastus.cloudapp.azure.com
```

The label must be unique within the region. Confirm it resolves publicly before
going further, or the ACME challenge will fail and Caddy will back off:

```bash
dig +short reli-store-demo.eastus.cloudapp.azure.com @1.1.1.1
```

**2. Open port 443**

```bash
NSG=$(az network nsg list -g "$RG" --query "[0].name" -o tsv)
az network nsg rule create -g "$RG" --nsg-name "$NSG" --name allow-https \
  --priority 320 --source-address-prefixes '*' --destination-port-ranges 443 \
  --protocol Tcp --access Allow
```

**Leave port 80 open.** Let's Encrypt's HTTP-01 challenge is answered there, and
Caddy serves the HTTP→HTTPS redirect from it. The live NSG is:

| priority | name | port | source |
|---|---|---|---|
| 300 | `allow-ssh-from-me` | 22 | `104.28.26.0/24` |
| 310 | `allow-http` | 80 | `*` |
| 320 | `allow-https` | 443 | `*` |

**3. Record the FQDN and redeploy**

Put it in `deploy/.vm`:

```
VM_FQDN=reli-store-demo.eastus.cloudapp.azure.com
```

Then `./deploy.sh`. That one variable drives everything: `deploy.sh` derives
`SITE_HOST` and `SITE_URL` from it and passes `SITE_HOST` into the container, and
the [Caddyfile](deploy/Caddyfile) uses it as the site address:

```
{$SITE_HOST} {
    ...
}
```

A hostname with no `auto_https off` is Caddy's trigger to obtain and renew the
certificate itself and to redirect HTTP. With `VM_FQDN` empty, `deploy.sh`
instead sets `SITE_HOST` to `http://<ip>` — that `http://` prefix is what tells
Caddy to serve plain HTTP and not attempt ACME.

### Verify it worked

```bash
HOST=reli-store-demo.eastus.cloudapp.azure.com
curl -s -o /dev/null -w "https %{http_code}, tls verify %{ssl_verify_result}\n" "https://$HOST/"
curl -s -o /dev/null -w "http  %{http_code} → %{redirect_url}\n" "http://$HOST/"
```

Expected: `https 200, tls verify 0` and `http 308 → https://…`.

Checking the **issuer** needs care. If your machine runs an in-path TLS
inspector — Cloudflare Zero Trust / WARP does — `openssl s_client` from here
shows you *its* certificate (`CN = Gateway CA - Cloudflare Managed G1`), not
Let's Encrypt's. Ask the VM instead, which is not behind it:

```bash
source deploy/.vm
ssh "$VM_USER@$VM_IP" \
  "echo | openssl s_client -connect $VM_FQDN:443 -servername $VM_FQDN 2>/dev/null \
   | openssl x509 -noout -issuer -dates"
```

```
issuer=C = US, O = Let's Encrypt, CN = YE2
notBefore=Sep 28 18:10:55 2026 GMT
notAfter=Dec 27 18:10:54 2026 GMT
```

Or confirm the stored certificate's ACME directory, which survives log rotation
and container restarts:

```bash
ssh "$VM_USER@$VM_IP" "cd reli-store/deploy && \
  sudo docker compose exec -T caddy sh -c 'find /data -name \"*.crt\"'"
# → /data/caddy/certificates/acme-v02.api.letsencrypt.org-directory/<fqdn>/<fqdn>.crt
```

Caddy renews automatically. Grepping its log for `certificate obtained` only
works on the run that first issued the cert, so it comes back empty later — use
one of the two checks above instead.

### Who can reach what

[deploy/Caddyfile](deploy/Caddyfile) puts basic auth on the endpoints that can
change behaviour or force work, and leaves the product page public:

| path | access |
|------|--------|
| `/`, `/static/*`, `/api/report`, `/api/schema` | public |
| `/settings`, `/api/settings`, `/api/run` | basic auth (`admin` + generated password) |

`/api/run` additionally gets `flush_interval -1`, without which Caddy buffers the
SSE stream and the trace appears all at once at the end instead of drawing one
mark per query.

### Tear it down

```bash
cd deploy && ./tear-down.sh
```

Deletes the whole resource group after you type its name to confirm.
Irreversible — VM, disk, public IP and demo database. A `Standard_B2s` left
running costs about $35/month.

### Runtime differences from local

| | local | deployed |
|---|---|---|
| Server | Flask dev server | gunicorn, `gthread`, 1 worker × 16 threads |
| Bind | `127.0.0.1:5001` | `0.0.0.0:5001`, reached only via Caddy |
| Scheme | `http://localhost:5001` | HTTPS on the Azure FQDN |
| Postgres | Homebrew 14.20, `trust`, no password | container, generated password, no host port |
| Python | 3.14.7 | 3.12 — widest wheel support, nothing here needs 3.13+ |
| Request timeout | none | 300 s |
| Seeding | you run `seed.py` | [deploy/entrypoint.sh](deploy/entrypoint.sh), once, only if the schema is absent |
| `service.instance.id` | `123` | `azure-<ip>` — so traces are attributable |

Two constraints are deliberate and worth not "fixing":

**One gunicorn worker.** The admin settings are a module-level dict, so each
worker would get its own copy and a save on `/settings` would apply only to
whichever worker answered — intermittently. Threads give the concurrency the SSE
endpoint needs. Making this multi-worker means moving settings into Postgres or
Redis.

**A 300-second timeout.** Gunicorn defaults to 30 s and this app is deliberately
slow; at the maximum 100 ms latency a report takes about two minutes.

For troubleshooting, the deployment gotchas, and the four bugs fixed along the
way, see **[deploy/README.md](deploy/README.md)**.

---

## 7. Known behaviour, so it isn't mistaken for a bug

| Thing | Why |
|-------|-----|
| The report page takes seconds | The point. Each round trip pays the simulated latency again. |
| Settings reset on restart | In-memory dict. A deploy reverts them to `n+1` / 2 ms / 100 rows. |
| Only one gunicorn worker | More workers each get their own settings dict, so saves would apply intermittently. |
| `db_time_ms` grows with latency | Scheduler wakeup after `sleep()` lands inside the next `execute()`. Clean only at 0 ms. |
| LCP shows 0 | The agent flushes it only after a user interaction. |
| No browser data without visitors | Browser events need a real browser running the JS; `curl` contributes nothing. |
| `settings.html` has no browser agent | Never added. Store page only. |
| Fonts fall back offline | Archivo and IBM Plex Mono load from Google Fonts. Cosmetic. |
| `seed.py` wipes the tables | `DROP TABLE IF EXISTS` first. Idempotent, not additive. |
