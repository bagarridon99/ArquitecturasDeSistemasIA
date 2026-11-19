"""PostgreSQL connection pool (psycopg 3, async)."""
from psycopg_pool import AsyncConnectionPool

from common.config import DATABASE_URL


def make_pool(max_size: int = 5) -> AsyncConnectionPool:
    """Pool that opens lazily: call `await pool.open(wait=False)` at startup."""
    return AsyncConnectionPool(
        DATABASE_URL, min_size=1, max_size=max_size, open=False,
        kwargs={"autocommit": True})
