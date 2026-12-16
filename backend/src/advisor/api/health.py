"""``GET /v1/health``: liveness plus dependency status (``Health`` schema)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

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


def database_check(engine: AsyncEngine) -> DependencyCheck:
    """Ping through the app's shared async engine."""

    async def check() -> Status:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return "ok"

    return check
