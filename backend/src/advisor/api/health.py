"""``GET /v1/health``: liveness plus dependency status (``Health`` schema)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from advisor import __version__

Status = Literal["ok", "degraded", "down"]
DependencyCheck = Callable[[], Awaitable[Status]]

router = APIRouter(tags=["Health"])


class Health(BaseModel):
    status: Status
    version: str
    dependencies: dict[str, Status]


def overall(deps: dict[str, Status]) -> Status:
    """Down if any dependency is down, degraded if any is degraded, otherwise ok."""
    values = set(deps.values())
    if "down" in values:
        return "down"
    if "degraded" in values:
        return "degraded"
    return "ok"


async def _run(check: DependencyCheck, limit_s: float) -> Status:
    try:
        return await asyncio.wait_for(check(), limit_s)
    except Exception:  # any failure, including the timeout, means the dependency is down
        return "down"


@router.get("/v1/health", operation_id="getHealth", response_model=Health)
async def get_health(request: Request) -> Health:
    checks: dict[str, DependencyCheck] = request.app.state.health_checks
    timeout: float = request.app.state.settings.health_check_timeout
    names = list(checks)
    results = await asyncio.gather(*(_run(checks[n], timeout) for n in names))
    deps = dict(zip(names, results, strict=True))
    return Health(status=overall(deps), version=__version__, dependencies=deps)


def database_check(database_url: str) -> DependencyCheck:
    from sqlalchemy import create_engine, text

    engine = create_engine(database_url, pool_pre_ping=True, pool_size=1, max_overflow=0)

    def _ping() -> Status:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return "ok"

    async def check() -> Status:
        return await asyncio.to_thread(_ping)

    return check
