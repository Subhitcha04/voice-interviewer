"""Apply schema.sql. Run: python -m app.db.migrate

Day 0 uses one idempotent SQL file instead of Alembic. Pitfall to remember: this only ever
ADDS. The first time you need to change an existing column, switch to Alembic (or numbered
SQL files) *before* there is data you care about.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import asyncpg

from app.config import settings

SCHEMA = Path(__file__).with_name("schema.sql")


async def apply_schema(conn: asyncpg.Connection) -> None:
    # simple-query protocol (no args) lets asyncpg run a multi-statement script
    # Several pods start at once on a deploy: serialise the DROP/CREATE TRIGGER statements with an advisory lock.
    await conn.execute("SELECT pg_advisory_lock(727274)")
    try:
        await conn.execute(SCHEMA.read_text(encoding="utf-8"))
    finally:
        await conn.execute("SELECT pg_advisory_unlock(727274)")


async def main() -> None:
    conn = await asyncpg.connect(settings.database_url)
    try:
        await apply_schema(conn)
        print("schema applied")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
