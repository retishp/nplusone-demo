"""Manual OpenTelemetry touches on top of the auto-instrumentation.

`opentelemetry-instrument` already produces:

    spans    one per HTTP request (Flask), one per query (psycopg)
    metrics  http.server.request.duration, http.server.active_requests,
             plus process/runtime metrics from the system-metrics package

What it cannot know is which strategy produced them. This module adds:

    a span    `build_report`, tagged with strategy, query count and latency
    metrics   `reli.report.*`, the same figures as instruments you can alert on

The span is what you read when debugging one slow request. The metrics are what
you chart and alert on, because you cannot alert on a span attribute across a
fleet. `reli.report.queries` is the interesting one: it stays flat per request on
a healthy fetch and grows with the table under N+1.

    SELECT average(reli.report.queries) FROM Metric FACET reli.strategy TIMESERIES

Everything here uses only the OpenTelemetry API. Without `opentelemetry-instrument`
there is no SDK configured, so spans are non-recording and instruments discard
their measurements — the app runs uninstrumented just the same.
"""

from opentelemetry import metrics, trace

tracer = trace.get_tracer("reli.store")
meter = metrics.get_meter("reli.store")

# Buckets chosen around the two outcomes this demo produces: 1 query, or one per
# customer plus one per order. Without explicit buckets the default boundaries
# top out at 10000 and the interesting values all land in one bucket.
report_queries = meter.create_histogram(
    "reli.report.queries",
    unit="{query}",
    description="Database round trips needed to build one report",
    explicit_bucket_boundaries_advisory=[1, 2, 5, 10, 50, 100, 500, 1000, 2000, 5000],
)

report_duration = meter.create_histogram(
    "reli.report.duration",
    unit="s",
    description="Wall-clock time to build one report",
)

round_trips = meter.create_counter(
    "reli.db.round_trips",
    unit="{query}",
    description="Total database round trips, by strategy",
)


def report_span(strategy, latency_ms):
    """Span covering one report build. Use as a context manager."""
    return tracer.start_as_current_span(
        "build_report",
        attributes={
            "reli.strategy": strategy,
            "reli.simulated_latency_ms": latency_ms,
        },
    )


def annotate_report(strategy, stats, figures):
    """Record the outcome of a report build, on both the span and the metrics."""
    span = trace.get_current_span()
    if span.is_recording():
        span.set_attribute("reli.query_count", stats["queries"])
        span.set_attribute("reli.elapsed_ms", stats["elapsed_ms"])
        span.set_attribute("reli.query_time_ms", stats["db_time_ms"])
        span.set_attribute("reli.customers", figures["customers"])
        span.set_attribute("reli.orders", figures["orders"])
        span.set_attribute(
            "reli.queries_per_customer",
            round(stats["queries"] / figures["customers"], 3)
            if figures["customers"]
            else 0,
        )

    # Dimensions stay low-cardinality so these are cheap to aggregate: strategy
    # is one of two values, latency is an operator-chosen setting.
    dims = {
        "reli.strategy": strategy,
        "reli.simulated_latency_ms": stats["latency_ms"],
    }
    report_queries.record(stats["queries"], dims)
    report_duration.record(stats["elapsed_ms"] / 1000.0, dims)
    round_trips.add(stats["queries"], dims)
