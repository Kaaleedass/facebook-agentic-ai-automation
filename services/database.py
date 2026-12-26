
"""Shared PostgreSQL connection pool."""
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from config import DATABASE_URL

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is missing from .env")

_pool = None


def get_pool():
    """Return the shared PostgreSQL connection pool."""
    global _pool

    if _pool is None:
        _pool = ConnectionPool(
            conninfo=DATABASE_URL,
            min_size=1,
            max_size=10,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            open=False,
        )
        _pool.open(wait=True)

    return _pool


def close_pool():
    """Close the shared connection pool during shutdown."""
    global _pool

    if _pool is not None:
        _pool.close()
        _pool = None
