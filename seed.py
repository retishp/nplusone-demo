"""Create the demo schema and load sample data.

Safe to re-run: it drops and rebuilds the three tables each time.
"""

import random

from db import connect

CUSTOMERS = 200
ORDERS_PER_CUSTOMER = (2, 8)
ITEMS_PER_ORDER = (1, 5)

FIRST_NAMES = [
    "Ada", "Grace", "Alan", "Katherine", "Linus", "Margaret", "Dennis",
    "Barbara", "Ken", "Radia", "Tim", "Anita", "Guido", "Shafi", "Bjarne",
]
LAST_NAMES = [
    "Lovelace", "Hopper", "Turing", "Johnson", "Torvalds", "Hamilton",
    "Ritchie", "Liskov", "Thompson", "Perlman", "Berners-Lee", "Borg",
    "van Rossum", "Goldwasser", "Stroustrup",
]
CITIES = [
    "Portland", "Austin", "Atlanta", "Boston", "Denver",
    "Seattle", "Chicago", "Raleigh", "Phoenix", "Baltimore",
]
PRODUCTS = [
    ("Mechanical keyboard", 129.00),
    ("27-inch monitor", 349.50),
    ("USB-C dock", 189.99),
    ("Noise-cancelling headphones", 279.00),
    ("Laptop stand", 59.95),
    ("Webcam 1080p", 89.00),
    ("Ergonomic mouse", 74.25),
    ("Desk lamp", 42.00),
    ("External SSD 1TB", 119.00),
    ("Cable organizer kit", 18.50),
]

SCHEMA = """
DROP TABLE IF EXISTS order_items;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS customers;

CREATE TABLE customers (
    id        SERIAL PRIMARY KEY,
    name      TEXT NOT NULL,
    email     TEXT NOT NULL,
    city      TEXT NOT NULL,
    signed_up DATE NOT NULL DEFAULT CURRENT_DATE
);

CREATE TABLE orders (
    id          SERIAL PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    placed_at   TIMESTAMP NOT NULL,
    status      TEXT NOT NULL
);

CREATE TABLE order_items (
    id          SERIAL PRIMARY KEY,
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    product     TEXT NOT NULL,
    quantity    INTEGER NOT NULL,
    unit_price  NUMERIC(10, 2) NOT NULL
);

CREATE INDEX idx_orders_customer_id ON orders(customer_id);
CREATE INDEX idx_order_items_order_id ON order_items(order_id);
"""


def main():
    random.seed(42)

    with connect() as conn, conn.cursor() as cur:
        cur.execute(SCHEMA)

        customers = []
        for i in range(CUSTOMERS):
            first = random.choice(FIRST_NAMES)
            last = random.choice(LAST_NAMES)
            name = f"{first} {last}"
            email = f"{first.lower()}.{last.lower().replace(' ', '')}{i}@example.com"
            customers.append((name, email, random.choice(CITIES)))

        cur.executemany(
            "INSERT INTO customers (name, email, city) VALUES (%s, %s, %s)",
            customers,
        )

        cur.execute("SELECT id FROM customers ORDER BY id")
        customer_ids = [row[0] for row in cur.fetchall()]

        orders = []
        for customer_id in customer_ids:
            for _ in range(random.randint(*ORDERS_PER_CUSTOMER)):
                orders.append(
                    (
                        customer_id,
                        random.randint(0, 365),
                        random.choice(["pending", "shipped", "delivered", "returned"]),
                    )
                )

        cur.executemany(
            "INSERT INTO orders (customer_id, placed_at, status) "
            "VALUES (%s, now() - make_interval(days => %s), %s)",
            orders,
        )

        cur.execute("SELECT id FROM orders ORDER BY id")
        order_ids = [row[0] for row in cur.fetchall()]

        items = []
        for order_id in order_ids:
            for product, price in random.sample(
                PRODUCTS, random.randint(*ITEMS_PER_ORDER)
            ):
                items.append((order_id, product, random.randint(1, 3), price))

        cur.executemany(
            "INSERT INTO order_items (order_id, product, quantity, unit_price) "
            "VALUES (%s, %s, %s, %s)",
            items,
        )

        conn.commit()

        print(f"customers:   {len(customer_ids):>6,}")
        print(f"orders:      {len(order_ids):>6,}")
        print(f"order_items: {len(items):>6,}")


if __name__ == "__main__":
    main()
