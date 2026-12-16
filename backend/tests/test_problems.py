from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from advisor.common.problems import PROBLEM_JSON, ProblemError, install_problem_handlers


class Body(BaseModel):
    symbol: str
    qty: int


def _client() -> TestClient:
    app = FastAPI()
    install_problem_handlers(app)

    @app.get("/conflict")
    def conflict():
        raise ProblemError(409, "Run already finished", headers={"X-Test": "1"})

    @app.post("/things")
    def things(body: Body):
        return body

    return TestClient(app)


def test_problem_error_is_rfc9457():
    r = _client().get("/conflict")
    assert r.status_code == 409
    assert r.headers["content-type"] == PROBLEM_JSON
    assert r.headers["x-test"] == "1"
    assert r.json() == {
        "type": "https://errors.vahxa.dev/conflict",
        "title": "Conflict",
        "status": 409,
        "detail": "Run already finished",
        "instance": "/conflict",
    }


def test_unknown_route_is_problem_404():
    r = _client().get("/nope")
    assert r.status_code == 404
    assert r.headers["content-type"] == PROBLEM_JSON
    assert r.json()["status"] == 404


def test_validation_errors_list_fields():
    r = _client().post("/things", json={"symbol": "AAPL", "qty": "many"})
    assert r.status_code == 400
    body = r.json()
    assert body["title"] == "Bad Request"
    assert body["errors"][0]["field"] == "qty"
