"""REST API gateway (``specs/openapi.yaml``)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from advisor import __version__
from advisor.api import health, market_data, me, trade_plans
from advisor.api.auth import TokenVerifier
from advisor.api.idempotency import IdempotencyMiddleware
from advisor.common.problems import install_problem_handlers
from advisor.common.settings import Settings, get_settings
from advisor.db.engine import make_engine


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if app.state.db_engine is not None:
            await app.state.db_engine.dispose()

    app = FastAPI(
        title="Investment Advisory Platform API",
        version=__version__,
        docs_url="/docs" if settings.environment == "dev" else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.health_checks = {}
    app.state.token_verifier = TokenVerifier.from_settings(settings)
    app.state.db_engine = make_engine(settings.database_url) if settings.database_url else None
    if app.state.db_engine is not None:
        app.state.health_checks["database"] = health.database_check(app.state.db_engine)

    install_problem_handlers(app)
    app.add_middleware(IdempotencyMiddleware)
    for module in (health, me, market_data, trade_plans):
        app.include_router(module.router)
    return app


def run() -> None:
    import uvicorn

    if sys.platform == "win32":  # psycopg's async mode cannot run on the default Proactor loop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    uvicorn.run("advisor.api.main:create_app", factory=True, host="0.0.0.0", port=8080)  # noqa: S104
