"""Map between the engine's dataclasses and the generated REST models (``TradePlanParams``, ``TradePlan``)."""

from __future__ import annotations

import uuid

from advisor.contracts import rest
from advisor.tradeplan import models as m


def _r4(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


def _r2(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


def params_from_contract(
    p: rest.TradePlanParams | None,
    *,
    default_horizon: m.Horizon = m.Horizon.swing,
    risk_modifier: float = 1.0,
) -> m.PlanParams:
    p = p or rest.TradePlanParams()
    rp = p.risk_profile or rest.RiskProfile()
    ts = p.trailing_stop or rest.TrailingStop()
    defaults = m.PlanParams()
    return m.PlanParams(
        horizon=m.Horizon(p.horizon) if p.horizon else default_horizon,
        entry_strategy=m.EntryStrategy(p.entry_strategy) if p.entry_strategy else None,
        stop_method=m.StopMethod(p.stop_method) if p.stop_method else defaults.stop_method,
        atr_multiplier=p.atr_multiplier,
        percent_stop=p.percent_stop,
        target_r_multiples=tuple(p.target_r_multiples) if p.target_r_multiples else defaults.target_r_multiples,
        min_reward_risk=p.min_reward_risk if p.min_reward_risk is not None else defaults.min_reward_risk,
        trailing_stop=m.TrailingStopParams(
            enabled=ts.enabled if ts.enabled is not None else True,
            method=str(ts.method or "atr_chandelier"),
            activate_at_r=ts.activate_at_r if ts.activate_at_r is not None else 1.0,
            atr_multiplier=ts.atr_multiplier if ts.atr_multiplier is not None else 3.0,
        ),
        time_stop_days=p.time_stop_days,
        risk_profile=m.RiskProfile(
            account_equity=rp.account_equity,
            risk_per_trade_pct=rp.risk_per_trade_pct if rp.risk_per_trade_pct is not None else 1.0,
            max_position_pct=rp.max_position_pct if rp.max_position_pct is not None else 10.0,
            allow_short=bool(rp.allow_short),
        ),
        risk_modifier=risk_modifier,
    )


def to_contract(
    plan: m.TradePlan,
    *,
    plan_id: uuid.UUID | None = None,
    recommendation_id: uuid.UUID | None = None,
    version: int | None = None,
) -> rest.TradePlan:
    e, s, rr, ps = plan.entry, plan.stop, plan.risk_reward, plan.position_sizing
    return rest.TradePlan(
        id=plan_id,
        recommendation_id=recommendation_id,
        version=version,
        symbol=plan.symbol,
        direction=rest.Direction(plan.direction.value),
        horizon=rest.Horizon(plan.horizon.value),
        reference_price=plan.reference_price,
        entry=rest.Entry(
            type=rest.EntryStrategy(e.type.value),
            order_type=rest.OrderType(e.order_type),
            price=e.price,
            zone_low=e.zone_low,
            zone_high=e.zone_high,
            trigger=e.trigger,
            valid_until=e.valid_until,
            scale_in=[rest.ScaleInItem(price=leg.price, fraction=leg.fraction) for leg in e.scale_in] or None,
        ),
        stop_loss=rest.StopLoss(
            price=s.price,
            method=rest.StopMethod(s.method.value),
            distance=_r4(s.distance),
            distance_pct=_r2(s.distance_pct),
            atr_multiple=_r2(s.atr_multiple),
            rationale=s.rationale,
        ),
        targets=[
            rest.Target(
                label=t.label,
                price=t.price,
                r_multiple=_r2(t.r_multiple),
                exit_fraction=t.exit_fraction,
                basis=t.basis,
            )
            for t in plan.targets
        ],
        trailing_stop=(
            rest.TrailingStopModel(
                enabled=True,
                method=rest.Method(plan.trailing_stop.method),
                activate_at_r=plan.trailing_stop.activate_at_r,
                atr_multiplier=plan.trailing_stop.atr_multiplier,
            )
            if plan.trailing_stop
            else None
        ),
        time_stop_days=plan.time_stop_days,
        risk_reward=rest.RiskReward(
            risk_per_share=_r4(rr.risk_per_share),
            reward_to_first_target=_r2(rr.reward_to_first_target),
            weighted_reward_risk=_r2(rr.weighted_reward_risk),
            expected_value_r=_r2(rr.expected_value_r),
        ),
        position_sizing=(
            rest.PositionSizing(
                shares=ps.shares,
                notional=_r2(ps.notional),
                risk_amount=_r2(ps.risk_amount),
                pct_of_equity=_r2(ps.pct_of_equity),
                capped_by=rest.CappedBy(ps.capped_by),
            )
            if ps
            else None
        ),
        invalidation=plan.invalidation,
        actionable=plan.actionable,
        warnings=list(plan.warnings),
        computed_at=plan.computed_at,
    )
