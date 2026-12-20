import os
from urllib.parse import urlparse

import asyncpg
import pytest
import pytest_asyncio

from app.db.migrate import apply_schema

TEST_DB = os.environ.get("TEST_DATABASE_URL")


def pytest_collection_modifyitems(config, items):
    if TEST_DB:
        return
    skip = pytest.mark.skip(reason="set TEST_DATABASE_URL to run Postgres integration tests")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)


@pytest_asyncio.fixture(scope="session")
async def pool():
    if not TEST_DB:
        pytest.skip("no TEST_DATABASE_URL")
    # Fresh schema every run => DROP SCHEMA public CASCADE. PITFALL: a mis-set TEST_DATABASE_URL pointing
    # at your dev DB would wipe it, so refuse anything whose database name does not end in _test.
    dbname = urlparse(TEST_DB).path.lstrip("/")
    if not dbname.endswith("_test"):
        pytest.exit(f"refusing to run: TEST_DATABASE_URL database '{dbname}' must end with _test", returncode=2)
    admin = await asyncpg.connect(TEST_DB)
    await admin.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    await apply_schema(admin)
    await admin.execute("SELECT 1")  # second apply below proves idempotency
    await apply_schema(admin)
    await admin.close()
    p = await asyncpg.create_pool(TEST_DB, min_size=2, max_size=12)
    yield p
    await p.close()


@pytest_asyncio.fixture
async def conn(pool):
    async with pool.acquire() as c:
        yield c


@pytest_asyncio.fixture
async def session_id(pool):
    """A fresh org -> candidate -> config -> invitation -> session chain."""
    async with pool.acquire() as c:
        org = await c.fetchval("INSERT INTO organizations (name) VALUES ('t') RETURNING id")
        role = await c.fetchval("INSERT INTO roles (org_id, title) VALUES ($1,'Backend') RETURNING id", org)
        cfg = await c.fetchval(
            "INSERT INTO interview_configs (org_id, role_id, version, config, rubric_version, status)"
            " VALUES ($1,$2,1,'{}','r1','published') RETURNING id", org, role)
        cand = await c.fetchval(
            "INSERT INTO candidates (org_id, email) VALUES ($1, gen_random_uuid()::text || '@x.io') RETURNING id", org)
        inv = await c.fetchval(
            "INSERT INTO invitations (org_id, candidate_id, config_id, token_hash, expires_at)"
            " VALUES ($1,$2,$3, gen_random_uuid()::text, now() + interval '7 days') RETURNING id", org, cand, cfg)
        sid = await c.fetchval("INSERT INTO sessions (org_id, invitation_id) VALUES ($1,$2) RETURNING id", org, inv)
        return sid
