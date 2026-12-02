"""Reli Store — web front end for the N+1 demo.

    .venv/bin/python server.py       →  http://127.0.0.1:5001

Two pages:
    /          the store's customer report, built with whatever the admin set
    /settings  admin controls, plus a live query trace

Routes:
    GET  /api/schema    row counts per table
    GET  /api/settings  current admin settings
    POST /api/settings  update them
    GET  /api/report    run a report using the saved settings (blocking JSON)
    GET  /api/run       run a report with explicit settings, streaming per query
"""

import json
import queue
import threading

from flask import Flask, Response, jsonify, request, send_from_directory

from db import connect
from report import BUILDERS, CUSTOMERS_SQL, ITEMS_SQL, JOINED_SQL, ORDERS_SQL
from report import Runner, serializable, totals
from telemetry import annotate_report, report_span

app = Flask(__name__, static_folder="static", static_url_path="/static")

MAX_LATENCY_MS = 100.0

# Admin settings. The store page reads these, so a change here is felt there —
# which is the whole point of the demo.
settings = {"strategy": "n+1", "latency_ms": 2.0, "top": 100}
settings_lock = threading.Lock()

# The client holds these and labels marks by level, so the stream does not have
# to repeat a SQL string 1,195 times.
TEMPLATES = {
    "n+1": {
        1: " ".join(CUSTOMERS_SQL.split()),
        2: " ".join(ORDERS_SQL.split()),
        3: " ".join(ITEMS_SQL.split()),
    },
    "efficient": {1: " ".join(JOINED_SQL.split())},
}


def sse(event, payload):
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def read_settings():
    with settings_lock:
        return dict(settings)


def clamp_latency(raw):
    return max(0.0, min(MAX_LATENCY_MS, float(raw)))


def execute(strategy, latency_ms, on_query=None):
    """Run one report. Returns (payload, error)."""
    try:
        with report_span(strategy, latency_ms):
            with connect() as conn, conn.cursor() as cur:
                run = Runner(cur, latency=latency_ms / 1000.0, on_query=on_query)
                report = BUILDERS[strategy](run)
                stats = run.stats()
                figures = totals(report)

            annotate_report(strategy, stats, figures)
            return {
                "stats": stats,
                "report": serializable(report),
                "totals": figures,
            }, None
    except Exception as exc:  # surfaced to the page rather than swallowed
        return None, f"{type(exc).__name__}: {exc}"


# ------------------------------------------------------------------- pages --


@app.route("/")
def store():
    return send_from_directory("static", "index.html")


@app.route("/settings")
def admin():
    return send_from_directory("static", "settings.html")


# --------------------------------------------------------------------- api --


@app.route("/api/schema")
def schema():
    with connect() as conn, conn.cursor() as cur:
        counts = {}
        for table in ("customers", "orders", "order_items"):
            cur.execute(f"SELECT count(*) FROM {table}")
            counts[table] = cur.fetchone()[0]
    return jsonify(counts)


@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "GET":
        return jsonify({**read_settings(), "max_latency_ms": MAX_LATENCY_MS})

    body = request.get_json(silent=True) or {}
    changes = {}

    if "strategy" in body:
        if body["strategy"] not in BUILDERS:
            return jsonify({"error": f"unknown strategy {body['strategy']!r}"}), 400
        changes["strategy"] = body["strategy"]

    if "latency_ms" in body:
        try:
            changes["latency_ms"] = clamp_latency(body["latency_ms"])
        except (TypeError, ValueError):
            return jsonify({"error": "latency_ms must be a number"}), 400

    if "top" in body:
        try:
            changes["top"] = max(5, min(200, int(body["top"])))
        except (TypeError, ValueError):
            return jsonify({"error": "top must be a whole number"}), 400

    with settings_lock:
        settings.update(changes)

    return jsonify({**read_settings(), "max_latency_ms": MAX_LATENCY_MS})


@app.route("/api/report")
def api_report():
    """Blocking run for the store page, using whatever the admin saved."""
    current = read_settings()
    payload, error = execute(current["strategy"], current["latency_ms"])
    if error:
        return jsonify({"error": error}), 500
    return jsonify({**payload, "settings": current})


@app.route("/api/run")
def api_run():
    """Streaming run for the settings page, with explicit parameters."""
    strategy = request.args.get("strategy", "n+1")
    if strategy not in BUILDERS:
        return jsonify({"error": f"unknown strategy {strategy!r}"}), 400

    try:
        latency_ms = clamp_latency(request.args.get("latency_ms", 0))
    except ValueError:
        return jsonify({"error": "latency_ms must be a number"}), 400

    def stream():
        events = queue.Queue()
        result = {}

        def work():
            try:
                result["payload"], result["error"] = execute(
                    strategy, latency_ms, on_query=events.put
                )
            finally:
                events.put(None)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        yield sse("meta", {"strategy": strategy, "sql": TEMPLATES[strategy]})

        while True:
            record = events.get()
            if record is None:
                break
            yield sse(
                "query",
                {
                    "n": record["n"],
                    "level": record["level"],
                    "offset_ms": record["offset_ms"],
                    "duration_ms": record["duration_ms"],
                    "rows": record["rows"],
                    "params": record["params"],
                },
            )

        worker.join()

        if result.get("error"):
            yield sse("failed", {"error": result["error"]})
        else:
            yield sse("done", result["payload"])

    return Response(
        stream(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5001, threaded=True, debug=False)
