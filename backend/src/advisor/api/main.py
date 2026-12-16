"""REST API gateway (``specs/openapi.yaml``)."""

from __future__ import annotations

from fastapi import FastAPI

from advisor import __version__
from advisor.api import health
from advisor.common.problems import install_problem_handlers
from advisor.common.settings import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(
        title="Investment Advisory Platform API",
        version=__version__,
        docs_url="/docs" if settings.environment == "dev" else None,
    )
    app.state.settings = settings
    app.state.health_checks = {}
    if settings.database_url:
        app.state.health_checks["database"] = health.database_check(settings.database_url)

    install_problem_handlers(app)
    app.include_router(health.router)
    return app


def run() -> None:
    import uvicorn

    uvicorn.run("advisor.api.main:create_app", factory=True, host="0.0.0.0", port=8080)  # noqa: S104
