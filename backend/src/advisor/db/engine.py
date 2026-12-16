"""Async database engine, created once per process from ``ADVISOR_DATABASE_URL``."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from advisor.common.problems import ProblemError


def make_engine(database_url: str, **kwargs) -> AsyncEngine:
    """``postgresql+psycopg://…`` works for both the sync (Alembic) and async (API) drivers.

    On Windows, psycopg's async mode needs a selector event loop (uvicorn and the tests set one).
    """
    return create_async_engine(database_url, pool_pre_ping=True, **kwargs)


async def connection(request: Request) -> AsyncIterator[AsyncConnection]:
    """FastAPI dependency: one connection and transaction per request, committed on success."""
    engine: AsyncEngine | None = getattr(request.app.state, "db_engine", None)
    if engine is None:
        raise ProblemError(503, "Database is not configured")
    async with engine.begin() as conn:
        yield conn
