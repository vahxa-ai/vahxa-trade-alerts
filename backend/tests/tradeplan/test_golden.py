"""The worked example in ARCHITECTURE.md §5.5, number for number."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from advisor.tradeplan import Direction, EntryStrategy, PlanParams, RiskProfile, StopMethod, compute_trade_plan
from advisor.tradeplan.contract import to_contract


@pytest.fixture
def plan(example_ctx):
    params = PlanParams(risk_profile=RiskProfile(account_equity=100_000, risk_per_trade_pct=1.0, max_position_pct=10))
    return compute_trade_plan(Direction.long, example_ctx, params, now=example_ctx.as_of)


def test_entry(plan):
    assert plan.entry.type is EntryStrategy.pullback  # chosen by default: price 0.8·ATR above EMA20
    assert plan.entry.order_type == "limit"
    assert plan.entry.price == 98.00
    assert (plan.entry.zone_low, plan.entry.zone_high) == (97.38, 98.63)
    # 5 trading days after Tue 2026-12-15 (weekends skipped)
    assert plan.entry.valid_until == datetime(2026, 12, 22, 21, 0, tzinfo=UTC)


def test_stop(plan):
    assert plan.stop.method is StopMethod.composite
    assert plan.stop.price == 95.17  # 95.80 − 0.625 = 95.175, rounded away from the entry
    assert plan.stop.distance == pytest.approx(2.83)
    assert plan.stop.atr_multiple == pytest.approx(1.132)
    assert plan.invalidation == "Daily close below 95.17 before fill"


def test_targets(plan):
    t1, t2 = plan.targets
    assert (t1.label, t1.price, t1.exit_fraction, t1.basis) == ("T1", 102.24, 0.5, "r_multiple")
    assert (t2.label, t2.price, t2.exit_fraction, t2.basis) == ("T2", 105.25, 0.5, "resistance")
    assert t1.r_multiple == pytest.approx(1.50, abs=0.005)
    assert t2.r_multiple == pytest.approx(2.56, abs=0.005)


def test_quality_gates(plan):
    assert plan.risk_reward.weighted_reward_risk == pytest.approx(2.03, abs=0.005)
    assert plan.risk_reward.expected_value_r == pytest.approx(0.67, abs=0.005)
    assert plan.actionable
    assert plan.warnings == ()


def test_sizing(plan):
    ps = plan.position_sizing
    assert ps.shares == 102  # risk budget allows 353, max position allows 102
    assert ps.capped_by == "max_position"
    assert ps.notional == pytest.approx(9996.0)
    assert ps.risk_amount == pytest.approx(288.66)


def test_trailing_and_time_stop(plan):
    assert plan.trailing_stop.activate_at_r == 1.0
    assert plan.trailing_stop.atr_multiplier == 3.0
    assert plan.time_stop_days == 10


def test_contract_shape(plan):
    body = to_contract(plan).model_dump(mode="json", by_alias=True, exclude_none=True)
    assert body["entry"] == {
        "type": "pullback",
        "orderType": "limit",
        "price": 98.0,
        "zoneLow": 97.38,
        "zoneHigh": 98.63,
        "validUntil": "2026-12-22T21:00:00Z",
    }
    assert body["stopLoss"]["price"] == 95.17
    assert body["riskReward"] == {
        "riskPerShare": 2.83,
        "rewardToFirstTarget": 1.5,
        "weightedRewardRisk": 2.03,
        "expectedValueR": 0.67,
    }
    assert body["positionSizing"]["cappedBy"] == "max_position"
    assert body["actionable"] is True


def test_cold_start_confidence_gives_same_ev(example_ctx):
    # C = 0.75 → p = 0.4 + 0.2·0.75 = 0.55, the p used in the example
    ctx = replace(example_ctx, win_probability=None, confidence=0.75)
    plan = compute_trade_plan(Direction.long, ctx, now=ctx.as_of)
    assert plan.risk_reward.win_probability == pytest.approx(0.55)
    assert plan.risk_reward.expected_value_r == pytest.approx(0.67, abs=0.005)
