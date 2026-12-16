"""``computeTradePlan``: the stateless calculator over stored bars."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncConnection

from advisor.api.auth import require
from advisor.api.market_data import SYMBOL_PATTERN, normalize_symbol
from advisor.common.problems import ProblemError
from advisor.contracts import rest
from advisor.db.engine import connection
from advisor.indicators import InsufficientHistory
from advisor.marketdata.context import load_market_context
from advisor.tradeplan import Direction, PlanInputError, compute_trade_plan
from advisor.tradeplan.contract import params_from_contract, to_contract

router = APIRouter(tags=["Trade Plans"])


class ComputeTradePlanRequest(rest.TradePlanParams):
    """The operation's inline request body: plan parameters plus what to plan."""

    symbol: str = Field(..., pattern=SYMBOL_PATTERN)
    direction: rest.Direction


@router.post(
    "/v1/trade-plans/compute",
    operation_id="computeTradePlan",
    response_model=rest.TradePlan,
    response_model_exclude_none=True,
    dependencies=[Depends(require(rest.Role.analyst))],
)
async def compute(body: ComputeTradePlanRequest, conn: AsyncConnection = Depends(connection)) -> rest.TradePlan:
    symbol = normalize_symbol(body.symbol)
    try:
        ctx = await load_market_context(conn, symbol)
        params = params_from_contract(body)
        plan = compute_trade_plan(Direction(body.direction.value), ctx, params, now=datetime.now(UTC))
    except (InsufficientHistory, PlanInputError) as e:
        raise ProblemError(422, str(e)) from e
    return to_contract(plan)
