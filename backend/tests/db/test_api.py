"""The market-data and trade-plan endpoints end to end, on stored bars."""

from datetime import UTC, datetime, timedelta

import httpx
import numpy as np
import pytest
from sqlalchemy import text

from advisor.api.main import create_app
from advisor.common.settings import Settings
from advisor.db.engine import connection
from advisor.indicators import compute
from advisor.marketdata.repository import BarRepository, BarRow

pytestmark = pytest.mark.anyio

T0 = datetime(2025, 1, 1, 21, tzinfo=UTC)
N = 300
CLOSES = np.round(50 * np.exp(0.002 * np.arange(N)) * (1 + 0.04 * np.sin(np.arange(N) / 6)), 2)


def _iso(i: int) -> str:
    return (T0 + timedelta(days=i)).isoformat().replace("+00:00", "Z")


@pytest.fixture
async def seeded(conn):
    await conn.execute(text("INSERT INTO instrument (symbol, asset_class, tick_size) VALUES ('TEST', 'equity', 0.01)"))
    await conn.execute(text("INSERT INTO instrument (symbol, asset_class, tick_size) VALUES ('NEW', 'equity', 0.01)"))
    rows = [
        BarRow(T0 + timedelta(days=i), c, round(c * 1.01, 2), round(c * 0.99, 2), c, 1e6 + i,
               adj_close=round(c * 0.98, 6) if i < 100 else c)
        for i, c in enumerate(CLOSES.tolist())
    ]
    repo = BarRepository(conn)
    await repo.upsert_bars("TEST", "1d", "polygon", rows)
    await repo.upsert_bars("NEW", "1d", "polygon", rows[:10])
    return conn


@pytest.fixture
async def client(seeded, verifier):
    app = create_app(Settings(database_url=None))
    app.state.token_verifier = verifier

    async def same_connection():
        yield seeded

    app.dependency_overrides[connection] = same_connection
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_bars_latest_by_default(client, auth_header):
    r = await client.get("/v1/market-data/test/bars?interval=1d&adjusted=false", headers=auth_header("viewer"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["symbol"], body["interval"], body["adjusted"], body["source"]) == ("TEST", "1d", False, "polygon")
    assert len(body["bars"]) == 100
    assert body["bars"][-1]["t"] == _iso(N - 1)
    assert body["bars"][-1]["c"] == CLOSES[-1]
    assert set(body["bars"][0]) == {"t", "o", "h", "l", "c", "v"}


async def test_bars_from_and_limit(client, auth_header):
    r = await client.get(f"/v1/market-data/TEST/bars?interval=1d&from={_iso(10)}&limit=3&adjusted=false",
                         headers=auth_header("viewer"))
    assert [b["t"] for b in r.json()["bars"]] == [_iso(10), _iso(11), _iso(12)]


async def test_bars_adjusted(client, auth_header):
    q = f"/v1/market-data/TEST/bars?interval=1d&from={_iso(0)}&limit=1"
    adj = (await client.get(q, headers=auth_header("viewer"))).json()["bars"][0]
    raw = (await client.get(q + "&adjusted=false", headers=auth_header("viewer"))).json()["bars"][0]
    assert adj["c"] == pytest.approx(raw["c"] * 0.98, abs=1e-6)
    assert adj["v"] == raw["v"]


async def test_unknown_symbol_is_404(client, auth_header):
    for url in ["/v1/market-data/NOPE/bars?interval=1d", "/v1/market-data/NOPE/indicators?interval=1d&names=sma_5"]:
        r = await client.get(url, headers=auth_header("viewer"))
        assert r.status_code == 404
        assert r.headers["content-type"] == "application/problem+json"


async def test_indicators_match_full_history(client, seeded, auth_header):
    """Values from `from` on equal those computed over the whole history (warm-up bars are fetched)."""
    r = await client.get(
        f"/v1/market-data/TEST/indicators?interval=1d&names=sma_20,macd&names=rsi_14&from={_iso(250)}&to={_iso(259)}",
        headers=auth_header("viewer"),
    )
    assert r.status_code == 200, r.text
    series = r.json()["series"]
    assert set(series) == {"sma_20", "rsi_14", "macd.line", "macd.signal", "macd.hist"}
    assert [p["t"] for p in series["sma_20"]] == [_iso(i) for i in range(250, 260)]

    full = (await BarRepository(seeded).get_bars("TEST", "1d")).bars  # adjusted, like the endpoint
    expected = compute(full, ["sma_20", "rsi_14", "macd"])
    # The API rounds to 6 decimal places, hence an absolute tolerance of half a unit there.
    for key, points in series.items():
        np.testing.assert_allclose([p["v"] for p in points], expected[key][250:260], rtol=0, atol=5e-7, err_msg=key)


async def test_indicator_warmup_is_null(client, auth_header):
    r = await client.get(f"/v1/market-data/TEST/indicators?interval=1d&names=sma_20&to={_iso(29)}",
                         headers=auth_header("viewer"))
    points = r.json()["series"]["sma_20"]
    assert len(points) == 30  # fewer than the default 500 bars exist up to `to`
    assert points[0]["v"] is None and points[18]["v"] is None and points[19]["v"] is not None


async def test_indicators_on_short_history_are_all_null(client, auth_header):
    r = await client.get("/v1/market-data/NEW/indicators?interval=1d&names=sma_50", headers=auth_header("viewer"))
    assert [p["v"] for p in r.json()["series"]["sma_50"]] == [None] * 10


async def test_compute_trade_plan(client, auth_header):
    body = {"symbol": "test", "direction": "long", "horizon": "swing",
            "riskProfile": {"accountEquity": 50000, "riskPerTradePct": 1.0}}
    r = await client.post("/v1/trade-plans/compute", json=body, headers=auth_header("analyst"))
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["symbol"] == "TEST"
    assert plan["stopLoss"]["price"] < plan["entry"]["price"] < plan["targets"][0]["price"]
    assert plan["positionSizing"]["shares"] > 0
    assert "stale_data" in plan["warnings"]  # the seeded bars end in 2025

    assert (await client.post("/v1/trade-plans/compute", json=body, headers=auth_header("viewer"))).status_code == 403


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"symbol": "NOPE", "direction": "long"}, 404),
        ({"symbol": "NEW", "direction": "long"}, 422),  # 10 bars is not enough history
        ({"symbol": "TEST", "direction": "sideways"}, 400),
        ({"direction": "long"}, 400),
    ],
)
async def test_compute_trade_plan_errors(client, auth_header, body, status):
    r = await client.post("/v1/trade-plans/compute", json=body, headers=auth_header("analyst"))
    assert r.status_code == status, r.text
