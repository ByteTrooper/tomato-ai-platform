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
        _pool = await asyncpg.create_pool(_dsn(), min_size=1, max_size=8, ssl="require", command_timeout=30)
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
