"""Integration tests against a real PostgreSQL + TimescaleDB.

Set ``ADVISOR_TEST_DATABASE_URL`` to a server where the user may create databases, e.g.
``postgresql+psycopg://advisor:advisor-dev@localhost:5432/postgres``. A fresh database is created
and migrated for the test session and dropped afterwards. Each test runs inside a transaction
that is rolled back. Without the variable these tests are skipped (CI always sets it).
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from advisor.common.settings import get_settings

BACKEND = Path(__file__).resolve().parents[2]
URL = os.environ.get("ADVISOR_TEST_DATABASE_URL")

@pytest.fixture(scope="session")
def anyio_backend():
    if sys.platform == "win32":  # psycopg's async mode cannot run on the Proactor loop
        return "asyncio", {"loop_factory": asyncio.SelectorEventLoop}
    return "asyncio"


@pytest.fixture(scope="session")
def database_url():
    if not URL:
        if os.environ.get("ADVISOR_REQUIRE_DB_TESTS"):  # set in CI: never pass by skipping
            pytest.fail("ADVISOR_TEST_DATABASE_URL is required when ADVISOR_REQUIRE_DB_TESTS is set")
        pytest.skip("ADVISOR_TEST_DATABASE_URL not set")
    admin_url = make_url(URL)
    name = f"advisor_test_{uuid.uuid4().hex[:8]}"
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = admin_url.set(database=name).render_as_string(hide_password=False)

    old = os.environ.get("ADVISOR_DATABASE_URL")
    os.environ["ADVISOR_DATABASE_URL"] = url
    get_settings.cache_clear()
    try:
        command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")
        yield url
    finally:
        if old is None:
            os.environ.pop("ADVISOR_DATABASE_URL", None)
        else:
            os.environ["ADVISOR_DATABASE_URL"] = old
        get_settings.cache_clear()
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
async def conn(database_url):
    """A connection inside a transaction that is rolled back after the test."""
    engine = create_async_engine(database_url, poolclass=NullPool)
    async with engine.connect() as c:
        tx = await c.begin()
        try:
            yield c
        finally:
            await tx.rollback()
    await engine.dispose()
