"""Shared connection settings for the N+1 demo."""

import os

import psycopg

DSN = os.environ.get(
    "DEMO_DSN",
    "postgresql://localhost:5432/nplusone_demo",
)


def connect():
    return psycopg.connect(DSN)
