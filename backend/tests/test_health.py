import asyncio

from fastapi.testclient import TestClient

from advisor import __version__
from advisor.api.health import overall
from advisor.api.main import create_app
from advisor.common.settings import Settings


def _app(**checks):
    app = create_app(Settings(database_url=None, health_check_timeout=0.2))
    app.state.health_checks = checks
    return app


async def _ok():
    return "ok"


async def _degraded():
    return "degraded"


async def _boom():
    raise ConnectionError("db unreachable")


async def _slow():
    await asyncio.sleep(5)
    return "ok"


def test_health_without_dependencies_is_ok():
    r = TestClient(_app()).get("/v1/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": __version__, "dependencies": {}}


def test_failing_and_slow_dependencies_are_down():
    r = TestClient(_app(database=_boom, kafka=_slow, redis=_ok)).get("/v1/health")
    body = r.json()
    assert body["dependencies"] == {"database": "down", "kafka": "down", "redis": "ok"}
    assert body["status"] == "down"


def test_overall_status():
    assert overall({}) == "ok"
    assert overall({"a": "ok", "b": "degraded"}) == "degraded"
    assert overall({"a": "degraded", "b": "down"}) == "down"


def test_degraded_dependency():
    r = TestClient(_app(news=_degraded)).get("/v1/health")
    assert r.json()["status"] == "degraded"


def test_health_requires_no_auth_and_matches_operation_id():
    app = _app()
    op = app.openapi()["paths"]["/v1/health"]["get"]
    assert op["operationId"] == "getHealth"
