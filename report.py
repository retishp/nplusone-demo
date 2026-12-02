"""Report builders, shared by the CLI (app.py) and the web server (server.py).

Two strategies produce a byte-identical customer order report:

    build_n_plus_one()  1 + N + M queries — one per row, at every level
    build_efficient()   1 query — two LEFT JOINs and a GROUP BY

Every query goes through Runner, which records when it started, how long it
took, and which level of the hierarchy it belongs to. That record is what the
front end draws as a trace.
"""

import time
from collections import defaultdict
from decimal import Decimal

CUSTOMERS_SQL = "SELECT id, name, email, city FROM customers ORDER BY id"

ORDERS_SQL = (
    "SELECT id, placed_at, status FROM orders "
    "WHERE customer_id = %s ORDER BY placed_at DESC"
)

ITEMS_SQL = (
    "SELECT product, quantity, unit_price FROM order_items "
    "WHERE order_id = %s ORDER BY id"
)

JOINED_SQL = """
SELECT c.id, c.name, c.email, c.city,
       o.id, o.placed_at, o.status,
       COUNT(oi.id)                                  AS item_count,
       COALESCE(SUM(oi.quantity * oi.unit_price), 0)  AS order_total
FROM customers c
LEFT JOIN orders o       ON o.customer_id = c.id
LEFT JOIN order_items oi ON oi.order_id = o.id
GROUP BY c.id, c.name, c.email, c.city, o.id, o.placed_at, o.status
ORDER BY c.id, o.placed_at DESC
"""


class Runner:
    """Executes queries, timing each one and reporting it to an observer.

    latency simulates network distance to the database, in seconds. Postgres on
    localhost answers in well under a millisecond, which hides most of the cost
    of N+1; a managed database a few milliseconds away does not.
    """

    LEVELS = {1: "customers", 2: "orders", 3: "order_items"}

    def __init__(self, cursor, latency=0.0, on_query=None):
        self.cursor = cursor
        self.latency = latency
        self.on_query = on_query
        self.queries = []
        self.started = time.perf_counter()

    def __call__(self, sql, params=None, level=1):
        if self.latency:
            time.sleep(self.latency)

        offset = time.perf_counter() - self.started
        began = time.perf_counter()
        self.cursor.execute(sql, params)
        rows = self.cursor.fetchall()
        duration = time.perf_counter() - began

        record = {
            "n": len(self.queries) + 1,
            "level": level,
            "table": self.LEVELS[level],
            "offset_ms": round(offset * 1000, 3),
            "duration_ms": round(duration * 1000, 3),
            "rows": len(rows),
            "sql": " ".join(sql.split()),
            "params": [str(p) for p in (params or ())],
        }
        self.queries.append(record)
        if self.on_query:
            self.on_query(record)

        return rows

    @property
    def elapsed(self):
        return time.perf_counter() - self.started

    def stats(self):
        # db_time_ms is only a clean reading of database work when latency is 0.
        # Each sleep() deschedules the thread, and the cost of being woken again
        # lands inside the next execute() call — see the README.
        elapsed_ms = self.elapsed * 1000
        count = len(self.queries)
        return {
            "queries": count,
            "elapsed_ms": round(elapsed_ms, 3),
            "per_query_ms": round(elapsed_ms / count, 3) if count else 0.0,
            "db_time_ms": round(sum(q["duration_ms"] for q in self.queries), 3),
            "latency_ms": round(self.latency * 1000, 3),
        }


def _customer(customer_id, name, email, city, orders):
    return {
        "id": customer_id,
        "name": name,
        "email": email,
        "city": city,
        "orders": orders,
        "order_count": len(orders),
        "lifetime_value": float(sum((o["total"] for o in orders), Decimal("0.00"))),
    }


def build_n_plus_one(run):
    """The anti-pattern: one query per row, at every level of the hierarchy."""
    report = []

    # 1 query.
    for customer_id, name, email, city in run(CUSTOMERS_SQL, level=1):
        # +1 query per customer.
        orders = run(ORDERS_SQL, (customer_id,), level=2)

        order_rows = []
        for order_id, placed_at, status in orders:
            # +1 query per order.
            items = run(ITEMS_SQL, (order_id,), level=3)
            total = sum(
                (quantity * unit_price for _, quantity, unit_price in items),
                Decimal("0.00"),
            )
            order_rows.append(
                {
                    "id": order_id,
                    "placed_at": placed_at.isoformat(),
                    "status": status,
                    "item_count": len(items),
                    "total": total,
                }
            )

        report.append(_customer(customer_id, name, email, city, order_rows))

    return report


def build_efficient(run):
    """One query, assembled in memory."""
    rows = run(JOINED_SQL, level=1)

    customers = {}
    orders_by_customer = defaultdict(list)

    for (
        customer_id,
        name,
        email,
        city,
        order_id,
        placed_at,
        status,
        item_count,
        order_total,
    ) in rows:
        customers[customer_id] = (name, email, city)
        if order_id is not None:
            orders_by_customer[customer_id].append(
                {
                    "id": order_id,
                    "placed_at": placed_at.isoformat(),
                    "status": status,
                    "item_count": item_count,
                    "total": order_total,
                }
            )

    return [
        _customer(customer_id, name, email, city, orders_by_customer[customer_id])
        for customer_id, (name, email, city) in customers.items()
    ]


BUILDERS = {"n+1": build_n_plus_one, "efficient": build_efficient}


def serializable(report):
    """Drop Decimals so the report survives json.dumps."""
    return [
        {
            **customer,
            "orders": [
                {**order, "total": float(order["total"])} for order in customer["orders"]
            ],
        }
        for customer in report
    ]


def totals(report):
    return {
        "customers": len(report),
        "orders": sum(c["order_count"] for c in report),
        "value": round(sum(c["lifetime_value"] for c in report), 2),
    }
