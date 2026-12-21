"""One asyncpg pool for the whole process."""
import pathlib

import asyncpg

from .config import settings

_pool: asyncpg.Pool | None = None


def _dsn() -> str:
    # Neon hands out channel_binding=require, which asyncpg does not understand.
    return settings.database_url.split("?")[0]


async def connect() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        # min_size matters more than it looks. With one warm connection, a burst of
        # concurrent requests makes the pool open new connections to Neon, and each
        # one pays for TCP, TLS and auth. That showed up as 500 ms of "auth" time in
        # the per-phase timings on the first burst after a deploy. Four warm
        # connections cover an ordinary burst; max_size still caps the total.
        _pool = await asyncpg.create_pool(_dsn(), min_size=4, max_size=10, ssl="require",
                                          command_timeout=30)
    return _pool


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool not initialised")
    return _pool


async def init_schema() -> None:
    schema = pathlib.Path(__file__).with_name("schema.sql").read_text()
    p = await connect()
    async with p.acquire() as conn:
        await conn.execute(schema)
