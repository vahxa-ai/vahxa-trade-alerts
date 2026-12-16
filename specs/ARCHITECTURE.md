# Investment Advisory Platform: Architecture

Companion to `openapi.yaml` (REST), `asyncapi.yaml` (events), `schema.sql` (database) and `UI_SPEC.md` (web client). All five live in `/specs`; `IMPLEMENTATION_PLAN.md` describes the build order.

## 1. System overview

```mermaid
flowchart LR
  subgraph Providers
    YF[Yahoo Finance]:::free
    PG[Polygon / Tiingo / FMP]:::paid
    AV[Alpha Vantage / Finnhub]:::paid
    NW[NewsAPI / Benzinga]:::paid
    SEC[SEC EDGAR / FRED]:::free
  end

  API[REST API Gateway<br/>openapi.yaml] -->|ingestion.job.requested| K[(Kafka)]
  SCH[Scheduler] --> K
  K --> PL[Ingestion Planner] -->|ingestion.task.provider| CW[Connector Workers<br/>rate limit · retry · fallback]
  Providers --> CW
  CW -->|*.raw| K
  CW --> OBJ[(Object store<br/>raw payloads)]
  K --> NORM[Normalizers & Enrichers<br/>symbol map · UTC · adjust · dedupe · sentiment]
  NORM --> DB[(Postgres + TimescaleDB<br/>+ pgvector)]

  API -->|analysis.run.requested| K
  K --> ORC[Orchestrator<br/>supervisor graph]
  ORC -->|agent.task.dispatched.*| AG
  subgraph AG[Agent pools]
    TA[Technical]
    FA[Fundamental]
    SA[News sentiment]
    RA[Risk]
  end
  AG <-->|MCP| MCP[MCP servers<br/>market-data · technicals · fundamentals · news · risk]
  MCP --> DB
  AG -->|agent.result.completed| ORC
  ORC -->|analysis.consolidated| TP[Trade-plan service<br/>deterministic]
  TP -->|recommendation.created<br/>tradeplan.generated| K
  K --> MON[Position monitor] -->|alert.triggered| K
  K --> WS[WebSocket gateway] --> Client
  classDef free fill:#e8f5e9
  classDef paid fill:#e3f2fd
```

**Design rules**

1. **All math happens in deterministic tools; the LLM only interprets it.** Indicators, ratios, levels and the trade plan come from code. The LLM agents read those numbers and weigh the evidence, so you can reproduce, test and audit every number.
2. **Agents get least-privilege tool access.** Each agent task carries `allowedTools`, and agents only read from the database.
3. **Every step leaves a record.** Each MCP call is logged to `agent.toolcall.log` / `tool_call_log`, and each recommendation stores its run, prompt version, model and `data_as_of`.

## 2. Data ingestion

### Provider adapters

Every provider implements one interface:

```python
class ProviderAdapter(Protocol):
    provider: str
    categories: set[DataCategory]
    async def fetch_bars(self, symbols, interval, start, end) -> RawPayload: ...
    async def fetch_quotes(self, symbols) -> RawPayload: ...
    async def fetch_fundamentals(self, symbol, statement, period) -> RawPayload: ...
    async def fetch_news(self, symbols, since) -> RawPayload: ...
    def normalize(self, raw: RawPayload) -> list[CanonicalRecord]: ...
```

| Category | Suggested priority chain (first succeeds wins) |
|---|---|
| Daily/intraday OHLCV | Polygon → Tiingo → Twelve Data → Yahoo Finance (dev only) |
| Fundamentals | FMP → Alpha Vantage → SEC EDGAR XBRL |
| Estimates | FMP / Finnhub |
| News | Benzinga / Polygon news → NewsAPI → Finnhub |
| Macro | FRED |

> **About Yahoo Finance:** Yahoo has no official public API. Libraries like `yfinance` call unofficial endpoints that can change or rate-limit at any time, and Yahoo's terms limit commercial use. Use it for prototyping and research only, and plan on a licensed provider in production.

### Pipeline (medallion)

| Layer | Where | What |
|---|---|---|
| Bronze | Object store + `raw_payload` + `*.raw` topics | Provider-native payload, content-hashed, replayable |
| Silver | `*.normalized` topics → `price_bar`, `financial_statement`, `news_article` … | Canonical symbol, UTC timestamps, split/dividend adjusted, validated (`high ≥ low`, gap and outlier flags), cross-source reconciliation by `conflictPolicy` |
| Gold | `indicator_value`, `key_metrics`, `sentiment_daily` | Derived features consumed by MCP tools |

**Reliability:**
- Per-provider token-bucket rate limiter, keyed on `data_source.rate_limit_*`
- Exponential backoff with jitter (3 attempts), then fall back to the next provider in the chain, then send to `ingestion.dlq`
- Idempotent upserts keyed on the natural primary key
- `Idempotency-Key` header on POST requests: per caller, kept 24 h; retries replay the stored response, a reused key with a different request is refused (422), a duplicate while the first is running gets 409 (table `idempotency_record`)

**Freshness SLA** (the orchestrator checks this before analysis):
- Daily bars: up to date as of the last close
- Quotes: under 15 minutes old
- Fundamentals: under 1 day after a filing
- News: under 15 minutes old

When data is stale and `refreshData=true`, the orchestrator emits an `ingestion.job.requested` event with `parentRunId` and waits for the job to finish.

## 3. Multi-agent orchestration

### Workflow (supervisor graph)

```mermaid
stateDiagram-v2
  [*] --> DataCheck
  DataCheck --> Ingesting: stale
  DataCheck --> Dispatch: fresh
  Ingesting --> Dispatch: job succeeded/partial
  Dispatch --> AgentsRunning: fan-out (parallel per symbol × agent)
  AgentsRunning --> Consolidating: all done OR deadline with quorum
  AgentsRunning --> Failed: quorum not met
  Consolidating --> Planning: signal is buy/sell and no veto
  Consolidating --> Done: hold / vetoed
  Planning --> Done
  Done --> [*]
```

The orchestrator is a **Temporal workflow** (one per run), chosen for durable retries, deadlines and long waits on ingestion. Kafka remains the event bus: the workflow publishes and consumes the events in `asyncapi.yaml` through activities. Each agent is an LLM tool-use loop with an MCP client session. A good agent loop looks like this:

1. Receive an `AgentTask` with its context, `allowedTools`, `maxToolCalls` and `deadline`.
2. Call MCP tools until it has enough evidence. The `tools/list` result is filtered by `allowedTools`.
3. Return **structured output** validated against the `AgentResult` JSON schema, with up to 2 retries if validation fails.

Default settings:
- **Quorum:** the technical agent plus 2 of the other 3. Missing agents are listed in `missingAgents` and lower the confidence (through coverage K).
- **Risk is required to act.** If the risk agent is missing, the run can still finish, but the action is forced to `hold` with the veto `risk_agent_missing`.
- **Timeouts:** 90 s per agent and 5 min per run.

### Agents

| Agent | Question it answers | Typical evidence | Output extras |
|---|---|---|---|
| **Technical** | Is price action and momentum favorable over the horizon? | Trend (EMA20/50/200 stack, ADX), momentum (RSI, MACD), volume (OBV, relative volume), relative strength vs. benchmark, patterns, support/resistance | `levels` (support, resistance, swing high/low, ATR) feed the trade plan |
| **Fundamental** | Is the business good, and is the price reasonable? | Growth, margins, ROIC, balance-sheet health (Piotroski, Altman Z), valuation vs. peers and history, DCF range, estimate revisions | Fair-value range, quality score |
| **News sentiment** | What is the narrative, and is it shifting? | Relevance-weighted sentiment trend (7d vs. 30d), news volume spikes, material events (M&A, guidance, litigation), filing summaries | Catalysts list |
| **Risk** | Is it safe to act now, and how large should the position be? | Realized/implied volatility, beta, liquidity (ADV, spread), earnings or event dates in the horizon, gap history, correlation to the portfolio | `veto` and `riskModifier` (0.5–1.0, multiplies position size). It is not directional. |
| **Macro** *(not in v1)* | Is the market regime supportive? | Rates, VIX regime, sector rotation, market breadth | Regime label. Kept in the enums for later; it has no horizon weight and does not count toward quorum. |

### MCP servers and tools

| Server | Tool | Input → output (summary) |
|---|---|---|
| `market-data-mcp` | `get_bars` | symbol, interval, lookback → OHLCV[] |
| | `get_quote` | symbol → quote |
| | `get_instrument` | symbol → profile, sector, peers |
| | `get_corporate_actions` | symbol, range → splits/dividends/earnings dates |
| `technicals-mcp` | `compute_indicators` | symbol, interval, `["rsi_14","macd","atr_14","ema_20","sma_50","sma_200","adx_14","obv"]` → latest + series |
| | `find_support_resistance` | symbol, interval, lookback → levels with touch counts and strength |
| | `detect_patterns` | symbol → patterns (flag, double bottom, breakout) with confidence |
| | `relative_strength` | symbol, benchmark, periods → RS percentiles |
| | `swing_points` | symbol, interval, pivot strength → recent swing highs/lows |
| `fundamentals-mcp` | `get_statements` | symbol, statement, period, n → normalized statements |
| | `get_metrics` | symbol → valuation, profitability, growth, health |
| | `peer_comparison` | symbol, metrics[] → percentile vs. industry peers |
| | `dcf_valuation` | symbol, assumptions? → fair-value range plus sensitivity |
| | `get_estimates` | symbol → consensus, revisions, price targets |
| `news-sentiment-mcp` | `search_news` | symbols, since, query? → articles with sentiment |
| | `sentiment_trend` | symbol, window → bucketed weighted sentiment and volume |
| | `detect_events` | symbol, since → material events classified |
| | `summarize_filing` | accession_no → key changes and risk factors |
| `risk-mcp` | `volatility_stats` | symbol → realized vol, ATR%, beta, max drawdown |
| | `liquidity_check` | symbol, notional → ADV, spread, % of ADV |
| | `event_calendar` | symbol, horizon → earnings or dividend dates inside the horizon |
| | `portfolio_correlation` | symbol, holdings → correlation, concentration |
| `tradeplan-mcp` | `compute_trade_plan` | symbol, direction, params, levels → `TradePlan` (the same code as `POST /v1/trade-plans/compute`) |

`find_support_resistance` and `swing_points` share one algorithm (`advisor/indicators/levels.py`): pivots with a strength of 3 bars per side, swing prices clustered within 0.5·ATR (a cluster is never wider than that), strength = recency-weighted touch count (half-life 60 bars) normalized to 0–1. Levels are returned **strongest first**. The trend label is up/down when close, EMA20, EMA50 and EMA200 are stacked and ADX ≥ 20, and range when ADX < 20. "Consolidating" means the last 10 bars span at most 2·ATR with a level within 1·ATR of the price.

All tools are annotated `readOnlyHint: true`. Use streamable HTTP transport with OAuth or mTLS between the orchestrator and the servers.

### Agent output contract

Every agent returns this JSON object (the AsyncAPI `AgentResult`):

```json
{
  "agentType": "technical",
  "symbol": "NVDA",
  "signal": "buy",
  "score": 0.48,
  "confidence": 0.72,
  "summary": "Uptrend intact (EMA20>50>200), RSI 58 cooling from 71, pullback to EMA20 on falling volume.",
  "keyFindings": [
    {"factor": "trend_stack", "value": "bullish", "impact": "bullish", "weight": 0.35},
    {"factor": "rsi_14", "value": 58.2, "impact": "neutral", "weight": 0.15}
  ],
  "levels": {"support": [96.0, 91.2], "resistance": [104.0, 105.5],
             "swingLow": 95.8, "swingHigh": 103.9, "atr14": 2.5, "ema20": 98.0},
  "dataAsOf": "2026-12-15T21:00:00Z"
}
```

The risk agent also returns `veto` (null or a reason code) and `riskModifier`. Every result also carries `model`, `promptVersion` and `usage` (tokens, tool calls, duration).

## 4. Consolidation

Notation for agent *i*:

| Symbol | Meaning |
|---|---|
| sᵢ ∈ [−1, 1] | Score |
| cᵢ ∈ [0, 1] | Confidence |
| wᵢ | Horizon weight |
| fᵢ ∈ (0, 1] | Freshness decay (e.g. e^(−age/half-life)) |

The steps:

```
effective weight   eᵢ = wᵢ · cᵢ · fᵢ
composite score    S  = Σ eᵢ·sᵢ / Σ eᵢ
agreement          A  = |Σ eᵢ·sign(sᵢ)| / Σ eᵢ            (1 = unanimous)
coverage           K  = Σ wᵢ(responded) / Σ wᵢ(requested)
confidence         C  = (Σ eᵢ / Σ wᵢ) · (0.5 + 0.5·A) · K   → then calibrate (isotonic) on historical outcomes
```

**Calibration cold start.** The isotonic calibrator needs history. Until a horizon has at least 100 closed outcomes (live or simulated), confidence is reported uncalibrated (`calibrated: false`) and the win probability used for expected value is the conservative mapping **p = 0.4 + 0.2·C**. The UI labels such confidence "uncalibrated".

**Default horizon weights.** These are directional agents only; the risk agent is a gate.

| Horizon | Technical | Fundamental | Sentiment |
|---|---|---|---|
| intraday | 0.60 | 0.10 | 0.30 |
| swing | 0.45 | 0.30 | 0.25 |
| position | 0.30 | 0.55 | 0.15 |
| long_term | 0.15 | 0.75 | 0.10 |

**Mapping S to an action:**

| Composite score S | Action |
|---|---|
| S ≥ 0.6 | strong_buy |
| 0.2 ≤ S < 0.6 | buy |
| −0.2 < S < 0.2 | hold |
| −0.6 < S ≤ −0.2 | sell |
| S ≤ −0.6 | strong_sell |

`ConsolidatedSignal.signal` uses the `Signal` enum and `Recommendation.action` uses `RecommendationAction`. They map one to one, except `neutral` ↔ `hold`. The consolidated signal is stored **after** the adjustments below.

Then three adjustments apply:
- If C < 0.5, demote the action one notch toward hold.
- If A < 0.4, record a conflict (e.g. "technical bullish vs. fundamental bearish") and cap the action at buy or sell.
- **Vetoes** force `hold` with an explanation. Examples: earnings within the horizon for swing trades, liquidity too low, a halt, `allowShort=false` with a sell signal on an instrument that isn't held, `risk_agent_missing`.

Finally, an LLM "synthesizer" step writes the `thesis`, `risks` and `rationale` **from the numbers above**. It cannot change S, C or the action.

## 5. Entry, exit and stop loss (trade-plan service)

The trade-plan service is deterministic. Its engine is `backend/src/advisor/tradeplan/` (the same code serves `POST /v1/trade-plans/compute`, the trade-plan service and `tradeplan-mcp`). It takes these inputs:
- The direction from the consolidated signal
- `levels` from the technical agent (or recomputed). Support and resistance lists are ordered **strongest first**.
- ATR(14)
- The horizon
- `TradePlanParams` and `RiskProfile`

### 5.1 Entry

| `entryStrategy` | Long rule (mirror for short) | When it is chosen by default |
|---|---|---|
| `pullback` | Zone = EMA20 ± 0.25·ATR, clipped so it stays above the nearest support. Limit order at the midpoint of the zone. | Price above the zone (> 0.25·ATR above EMA20), so waiting for a pullback makes sense; also inside the zone when confidence is below 0.7 |
| `breakout` | Buy-stop at the nearest resistance above the price + 0.1·ATR. Trigger: daily close above that resistance on volume > 1.5× the 20-day average. | Consolidation under resistance, tight range |
| `limit_at_support` | Limit at the strongest support + 0.1·ATR | Range-bound, mean reversion |
| `market` | Last price | Price already inside the zone with confidence ≥ 0.7; or price below the zone (a pullback limit would sit above the market); or no EMA20 |
| `scale_in` | 50% at the zone top, 50% at the zone bottom | Position or long-term horizon |

When several defaults apply, the first match wins in this order: `scale_in` (position or long-term horizon), `limit_at_support` (range-bound), `breakout` (consolidating), then the EMA20 rules for `pullback` and `market`.

The entry expires at the close of the Nth trading session after the data's session (intraday 1, swing 5, position 10, long_term 20). Trading days everywhere in §5 are sessions of the instrument's exchange calendar (NYSE rules for US venues, every day for crypto, weekdays for FX and exchanges not yet modelled). An `invalidation` rule, such as "daily close below 95.17 before fill", cancels the setup.

### 5.2 Stop loss

| `stopMethod` | Long stop |
|---|---|
| `atr` | entry − k·ATR (k: `atrMultiplier`, else intraday 1.0, swing 2.0, position 2.5, long_term 3.0) |
| `swing` | last swing low − 0.25·ATR buffer |
| `support_resistance` | strongest support below entry − 0.25·ATR |
| `percent` | entry·(1 − p) |
| `volatility` | entry − z·σ_daily·√(holding days)·entry, with z = 2 and holding days = the time-stop days |
| **`composite` (default)** | Structural stop: the swing low if it is below the entry, otherwise the strongest support below the entry, minus 0.25·ATR. The distance is clamped to **[1.0·ATR, 3.0·ATR]**: below 1 ATR the stop is widened to 1 ATR (too tight gets hit by noise); above 3 ATR the stop is kept but the plan is not actionable (warning `stop_too_wide`). With no structural level it falls back to the `atr` stop (warning `no_structural_level`). |

Risk per share: **R = |entry − stop|**, computed from the rounded prices (§5.6).

### 5.3 Exits (profit targets, trailing and time stops)

- **Targets:** T_k = entry ± m_k·R (default m = 1.5, 3.0). If there is resistance between the previous target (or the entry) and T_k, the target **snaps down** to just below the highest such resistance (resistance − 0.1·ATR). On position or long-term horizons, the analyst mean price target (else the DCF fair value) replaces the final target when it lies beyond the previous one.
- **Scale-out:** the position is split evenly across the targets (50% / 50% by default). After T1, move the stop to breakeven. Let the remainder run to the last target or the trailing stop.
- **Trailing stop:** Chandelier exit, highest high since entry − 3·ATR. It activates at +1R.
- **Time stop:** exit if the price hasn't reached +0.5R within N trading days (`timeStopDays`, else intraday 1, swing 10, position 30, long_term 90).
- **Signal exit:** a later analysis run that flips to sell or strong_sell closes the position.

**Quality gates:**
- Weighted reward:risk = Σ(exitFractionₖ · m_k) must be ≥ `minRewardRisk` (default 2.0); otherwise `actionable=false` with the warning `reward_risk_below_min`.
- Expected value: EV_R = p·RR − (1 − p), where *p* is the calibrated win probability from C (or the cold-start mapping in §4). The plan must have EV_R > 0; otherwise `actionable=false` with the warning `negative_expected_value`. With no confidence at all (the stateless calculator), EV is not computed and this gate is skipped.

**Warnings.** These make a plan not actionable: `reward_risk_below_min`, `negative_expected_value`, `stop_too_wide`, `position_size_zero`, `short_not_allowed`. These are informational: `no_structural_level`, `low_liquidity`, `earnings_within_horizon` (an earnings date inside the time-stop window; the consolidation veto decides whether that blocks the trade), `stale_data` (at least one completed exchange session is missing after the latest bar).

### 5.4 Position sizing

```
shares_risk = floor( equity · riskPerTradePct / R )
shares_cap  = floor( equity · maxPositionPct / entry )
shares_liq  = floor( 0.01 · ADV20 )                 # ≤1% of average daily volume
shares      = floor( min(shares_risk, shares_cap, shares_liq) · riskModifier )   # riskModifier from the risk agent (0.5–1.0)
```

`cappedBy` names whichever of the three terms is smallest (`risk_budget`, `max_position` or `liquidity`). Without an account equity, no sizing is computed.

### 5.5 Worked example (long, swing)

Inputs:
- Last price 100.00, ATR14 2.50, EMA20 98.00
- Swing low 95.80, support 96.00; resistances 104.00 and 105.50
- Equity $100k, risk 1%, max position 10%, risk modifier 1.0, ADV20 large enough not to bind

| Step | Calculation | Result |
|---|---|---|
| Strategy | Price 100.00 is 0.8·ATR above EMA20 (> 0.25·ATR, above the zone) → default `pullback` | |
| Entry (pullback) | 98.00 ± 0.625 → zone 97.375–98.625 (above support 96) | Limit **98.00**, zone 97.38–98.63 |
| Structural stop | swing low 95.80 − 0.625 = 95.175, rounded away from the entry | 95.17 |
| Clamp check | 98.00 − 95.17 = 2.83 = 1.13·ATR (inside [1, 3]) | Stop **95.17**, R = 2.83 |
| T1 | 98 + 1.5·2.83 = 102.245; no resistance in between; rounded toward the entry | **102.24** (1.50R, sell 50%) |
| T2 | 98 + 3·2.83 = 106.49; highest resistance in between is 105.50 → 105.50 − 0.25 | **105.25** (2.56R, sell 50%) |
| Reward:risk | 0.5·1.50 + 0.5·2.56 | **2.03** ✓ (≥ 2.0) |
| EV (p = 0.55, e.g. cold-start C = 0.75) | 0.55·2.03 − 0.45 | **+0.67R** ✓ |
| Size | risk budget: 1000/2.83 = 353 sh; cap: 10,000/98 = 102 sh | **102 shares** ($9,996, risk $288.66), `cappedBy: max_position` |
| Trailing stop | Chandelier 3·ATR, activates at 100.83 (+1R) | |
| Time stop | 10 trading days | |

This example is a golden test (`backend/tests/tradeplan/test_golden.py`); the numbers above must match the engine exactly.

### 5.6 Rounding

All prices are rounded to the instrument's `tick_size` so the plan is never more aggressive than computed:
- stops round **away** from the entry (the risk can only get wider)
- targets round **toward** the entry
- entries and zone edges round to the nearest tick (half up)

R, R-multiples, reward:risk and sizing are computed from the rounded prices, so every number in a plan agrees with the prices shown.

## 6. Monitoring, evaluation and operations

- **Recommendation lifecycle:**

  ```
  proposed ──(analyst)──▶ accepted ──(entry hit)──▶ active ──▶ target_hit | stopped_out | closed
     │                       │
     ├──(analyst)──▶ rejected └──(entry window passes / invalidated)──▶ expired
     └──(valid_until passes)──▶ expired
  ```

  People make the `proposed → accepted | rejected` and `→ closed` transitions (`PATCH /recommendations/{id}`); the monitor makes all the others.
- **Position monitor:** consumes `marketdata.quotes.live` and runs the state machine for **accepted and active** plans only. It updates trailing stops and emits `alert.triggered`. Results land in `recommendation_outcome` with `source = 'live'` (R-multiple, MFE and MAE).
- **Simulated outcomes:** so the track record does not depend on which recommendations people accepted, the nightly job also replays every non-hold recommendation's plan on daily bars and stores `source = 'simulated'` outcomes (a live outcome takes precedence).
- **Evaluation loop:** run a nightly job that computes metrics per agent, per horizon and per prompt version:
  - Hit rate and average R
  - Expectancy
  - Calibration (Brier score)

  Use them to re-tune the consolidation weights and the confidence calibrator. Backtest any weight change on point-in-time data (no look-ahead: use `reported_at` and `published_at`, never `period_end`).
- **Observability:** OpenTelemetry spans for the orchestrator, agents, tool calls, LLM calls and DB queries (`/v1/analysis/runs/{id}/trace`). Track token and cost metrics per run.
- **Security:**
  - Provider credentials live only in the vault (`credential_ref`).
  - Kafka uses SASL/SCRAM over TLS.
  - MCP servers use per-agent scopes.
  - Raw payload URLs are stored with credentials redacted.
  - The WebSocket gateway takes the token as a subprotocol, never in the query string.
  - Prompt-injection defense: news and filing text is passed to agents as quoted data, and agents cannot call any tool that writes.
- **Compliance:**
  - In many places (for example, the US), giving personalized investment advice for a fee requires registration as an investment adviser (SEC or state level).
  - Keep the disclaimer on every recommendation.
  - Keep immutable audit logs: the run, agent results, tool-call digests and model/prompt versions.
  - Keep a human approval step (`PATCH /recommendations/{id}`) before anything reaches order execution.

## 7. Stack

Decided for v1 (see `IMPLEMENTATION_PLAN.md` §2.1):

| Concern | Choice |
|---|---|
| Repository | Monorepo: `/specs`, `/backend` (Python services), `/web` (React), `/infra` |
| API | FastAPI (Python 3.12+); Pydantic models generated from `openapi.yaml` |
| Events | Kafka plus Schema Registry; models generated from `asyncapi.yaml` (`asyncapi generate models`) |
| Workflow | Temporal |
| Agents | Any tool-calling LLM with an MCP client (e.g. Claude Agent SDK, LangChain MCP adapters) |
| MCP servers | Python `mcp` SDK (FastMCP), streamable HTTP |
| Indicators | Own numpy implementation (`backend/src/advisor/indicators/`), cross-checked against TA-Lib in tests; cached in `indicator_value`. SMA, EMA, RSI, ATR and OBV match TA-Lib exactly; ADX uses Wilder's original seeding and MACD seeds each EMA separately, so both differ from TA-Lib during warm-up only. |
| Sentiment | FinBERT for bulk scoring plus an LLM for materiality and event extraction |
| Storage | PostgreSQL 16 + TimescaleDB + pgvector; S3 for bronze |
| Cache | Redis (quotes, rate-limit buckets) |
