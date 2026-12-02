"""Customer order report on the command line.

The default mode is the N+1 anti-pattern: it walks the data row by row, one
query per customer and one per order. Run `--mode efficient` for the
single-query version, or `server.py` for the web front end.
"""

import argparse

from db import connect
from report import BUILDERS, Runner, totals
from telemetry import annotate_report, report_span


def print_report(report, top):
    ranked = sorted(report, key=lambda c: c["lifetime_value"], reverse=True)

    print(f"\nTop {top} customers by lifetime value")
    print("-" * 66)
    print(f"{'customer':<26} {'city':<12} {'orders':>6} {'lifetime':>12}")
    print("-" * 66)
    for customer in ranked[:top]:
        print(
            f"{customer['name']:<26} {customer['city']:<12} "
            f"{customer['order_count']:>6} ${customer['lifetime_value']:>11,.2f}"
        )
    print("-" * 66)

    figures = totals(report)
    print(
        f"{figures['customers']:,} customers, "
        f"{figures['orders']:,} orders, "
        f"${figures['value']:,.2f} total"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=list(BUILDERS), default="n+1")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument(
        "--latency-ms",
        type=float,
        default=0.0,
        help="simulated per-query network latency, e.g. 2 for a remote database",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="print each query as it runs",
    )
    args = parser.parse_args()

    def trace(record):
        print(
            f"  {record['n']:>5}  {record['table']:<12} "
            f"{record['rows']:>3} rows  {record['duration_ms']:>7.3f}ms"
        )

    print(f"mode: {args.mode}")

    with report_span(args.mode, args.latency_ms):
        with connect() as conn, conn.cursor() as cur:
            run = Runner(
                cur,
                latency=args.latency_ms / 1000.0,
                on_query=trace if args.verbose else None,
            )
            report = BUILDERS[args.mode](run)
            stats = run.stats()

        annotate_report(args.mode, stats, totals(report))

    print_report(report, args.top)
    print(f"\nqueries executed: {stats['queries']:,}")
    print(f"elapsed:          {stats['elapsed_ms'] / 1000:.3f}s")
    print(f"time in database: {stats['db_time_ms'] / 1000:.3f}s")
    print(f"per query:        {stats['per_query_ms']:.3f}ms")


if __name__ == "__main__":
    main()
