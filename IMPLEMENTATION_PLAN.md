# Investment Advisory Platform: Implementation Plan (DRAFT)

Status: **draft, in progress** · last updated 2026-12-15

Built from the specs in `/specs`: `ARCHITECTURE.md`, `UI_SPEC.md`, `openapi.yaml` (49 paths, 63 operations), `asyncapi.yaml` and `schema.sql`. Section 2 records the decisions taken and how the spec inconsistencies were resolved; section 9 tracks progress.

## 1. Approach

- **Build the deterministic core first.** The trade-plan engine, indicators and consolidation maths are pure functions with a worked example in the spec (`ARCHITECTURE.md` §5.5). They are cheap to test, and every later layer (agents, UI, monitor) depends on them.
- **Get a thin vertical slice working early.** One provider, one symbol, daily bars, the technical agent only, and a trade plan you can see in the calculator. Widen it after that.
- **Keep specs as the source of truth.** Generate server stubs, client hooks, event models and Zod schemas from `openapi.yaml` / `asyncapi.yaml`, and fail CI when generated code drifts from them.
- **Start the UI in Phase 2** against MSW mocks so the frontend grows alongside the backend (as `UI_SPEC.md` §8 asks). Most UI pages land in Phases 5–6.

Rough durations assume a team of about 4–6 engineers (2–3 backend/data, 1 ML/agents, 1–2 frontend). They are placeholders until the team and scope are confirmed.

## 2. Decisions and spec consistency

### 2.1 Decisions

D1–D3 are adopted and the specs updated to match. D4–D9 are still open: they do not block Phase 0, but each one blocks the phase shown.

| # | Decision | Status | Choice / blocks |
|---|---|---|---|
| D1 | Backend language/framework | **Adopted** | FastAPI, Python 3.12+ (developed on 3.13) |
| D2 | Workflow engine | **Adopted** | Temporal for the orchestrator; Kafka stays the event bus |
| D3 | Repo layout | **Adopted** | Monorepo: `/specs`, `/backend`, `/web`, `/infra`. Specs moved into `/specs` |
| D4 | Launch data providers | Open, blocks Phase 1 production work | Proposed: Yahoo + SEC EDGAR + FRED in dev; Polygon or Tiingo + FMP in production |
| D5 | Live quote source | Open, blocks Phase 5 | Proposed: provider WebSocket feed with a polling fallback |
| D6 | LLM provider / models | Open, blocks Phase 4 | One provider for v1; model stored per agent in `agent_definition.model` |
| D7 | Identity provider | Open, no longer blocks Phase 2 | Token validation is provider-neutral (OIDC discovery/JWKS, configurable roles claim); Keycloak in local dev; production IdP to be confirmed |
| D8 | Hosting | Open, blocks Phase 7 | Kubernetes or a managed container platform |
| D9 | Regulatory position | Open, blocks external launch | Legal opinion needed before anyone outside the team sees a recommendation |

### 2.2 Spec inconsistencies (all resolved, 2026-12-15)

| # | Issue | Resolution | Files |
|---|---|---|---|
| 1 | No storage for user preferences | `user_preferences` table | schema |
| 2 | `alert` lacked `acknowledged`, `target_label`, `new_stop_price` | Columns added; `kind` constrained; per-user `alert_ack` table | schema, openapi |
| 3 | Recommendations didn't store model, prompt version, `data_as_of` | `recommendation.data_as_of` + `provenance`; `dataAsOf`/`provenance` in REST and events | schema, openapi, asyncapi |
| 4 | No storage behind `getDataSourceUsage` | `provider_usage` hypertable (hourly buckets) | schema |
| 5 | Missing `callback_url`, cancellation, `task_id` | Added to `analysis_run`, `agent_result`, `tool_call_log`; `stage` constrained | schema |
| 6 | No `market_cap` / tick size | `instrument.market_cap`, `tick_size`; `Instrument.tickSize`; plans round to tick size | schema, openapi, architecture |
| 7 | `trade_plan` lacked `horizon`, scale-in | `horizon`, `entry_scale_in` columns; scale-in in events too | schema, asyncapi |
| 8 | `listRecommendations` filters too narrow for the UI | Multi-value `action`/`status`, `horizon`, `sector`, `sort` | openapi, ui |
| 9 | No `GET /watchlists/{id}`, no bulk acknowledge | `getWatchlist`, `acknowledgeAlerts`; `listAlerts.kind` multi-value | openapi, ui |
| 10 | `listAnalysisRuns` had no date filter | `from`/`to` added | openapi |
| 11 | No field for the risk agent's sizing modifier | `riskModifier` (0.5–1.0) and `veto` on `AgentResult`, plus `usage`, `model`, `promptVersion` in events | all |
| 12 | REST vs. event id names differed | Events now use `id` for the resource's own id (`Recommendation`, `TradePlan`, `AlertTriggered`) | asyncapi, ui |
| 13 | WebSocket JWT allowed in the query string | Subprotocol only: `Sec-WebSocket-Protocol: advisor.v1, bearer.<JWT>` | asyncapi, architecture, ui |
| 14 | Lifecycle vs. monitor unclear | Full state diagram in architecture §6. Monitor tracks **accepted/active** only; the nightly job adds **simulated** outcomes for every non-hold recommendation (`recommendation_outcome.source`, `source` filter on performance) | architecture, schema, openapi, ui |
| 15 | Quorum could skip the risk agent | Quorum unchanged, but a missing risk agent forces `hold` (veto `risk_agent_missing`); `missingAgents` in REST | architecture, openapi |
| 16 | Calibration cold start | Below 100 closed outcomes per horizon: `calibrated: false`, p = 0.4 + 0.2·C; UI shows "uncalibrated" | architecture, schema, openapi, asyncapi, ui |
| 17 | Worked example contradicted the pullback default rule | Rule changed to "price > 0.5·ATR above EMA20"; example now states why pullback is chosen | architecture |
| 18 | `neutral` vs. `hold` | Mapping documented; consolidated signal stored after adjustments | architecture, openapi |
| 19 | Macro agent half-specified | Out of v1; kept in enums only | architecture |

Also aligned: `UI_SPEC.md` §8 now names the plan phase for each UI step, and §9 reflects 49 paths / 63 operations. Validation: OpenAPI passes `openapi-spec-validator`, AsyncAPI passes `asyncapi validate`, `schema.sql` parses with the Postgres parser (`pglast`). Running it against a real Postgres + TimescaleDB happens in Phase 0.

## 3. Phases

```mermaid
gantt
  dateFormat  YYYY-MM-DD
  axisFormat  %b
  section Backend
  P0 Foundations                 :p0, 2027-01-04, 3w
  P1 Ingestion MVP               :p1, after p0, 4w
  P2 Read APIs + trade-plan engine :p2, after p1, 3w
  P3 MCP servers                 :p3, after p2, 3w
  P4 Agents + orchestrator       :p4, after p3, 5w
  P5 Recommendations + realtime  :p5, after p4, 3w
  P6 Monitor, alerts, evaluation :p6, after p5, 4w
  P7 Hardening + launch          :p7, after p6, 3w
  section Web
  UI shell + mocks               :w1, after p1, 3w
  Chart, plan card, calculator   :w2, after w1, 3w
  Symbol workspace               :w3, after w2, 3w
  Live runs, recommendations     :w5, after p4, 3w
  Dashboard, alerts, perf, admin :w7, after w5, 5w
```

Dates are illustrative (an assumed start of 2027-01-04); the total is roughly 28 weeks end to end.

### Phase 0: Foundations (≈3 weeks)

**Goal:** an empty system that builds, deploys and runs migrations everywhere.

- Monorepo layout (D3); specs moved into `/specs` (done).
- Local stack with `docker-compose`: Postgres 16 + TimescaleDB + pgvector, Kafka + Schema Registry, Redis, MinIO (S3), Temporal, an OIDC dev IdP (e.g. Keycloak), and a vault (dev mode).
- Migrations: turn `schema.sql` into versioned Alembic migrations (the §2.2 fixes are already in `schema.sql`).
- Codegen in CI:
  - OpenAPI → FastAPI models/routers (e.g. `datamodel-code-generator`) and the Orval client.
  - AsyncAPI → Python and TypeScript event models; register schemas in the registry.
  - Spec linting (Spectral for OpenAPI, AsyncAPI CLI validate) and a drift check.
- Shared libraries: CloudEvents envelope with `ce_correlationid` and `traceparent`, Kafka producer/consumer wrappers, RFC 9457 problem responses, idempotency-key middleware, cursor pagination.
- Observability baseline: OpenTelemetry SDK, collector, traces/metrics/logs backend.
- CI/CD pipeline, environments (dev, staging), secrets via vault.
- `GET /v1/health`.

**Exit:** `docker compose up` gives a healthy stack; CI runs lint, codegen drift check and migrations on every PR.

### Phase 1: Data ingestion MVP (≈4 weeks)

**Goal:** daily bars, fundamentals, corporate actions and news for a seed universe (e.g. S&P 500) land in silver tables, reliably and replayably.

- Data-source management: `/v1/data-sources` CRUD, `test`, credentials written to the vault (only `credential_ref` stored).
- `ProviderAdapter` protocol and adapters, in this order: Yahoo (dev), SEC EDGAR, FRED, then one licensed OHLCV provider and FMP (per D4). Symbol mapping via `instrument_provider_symbol`.
- Ingestion pipeline:
  - `POST /v1/ingestion/jobs` → `ingestion.job.requested` → planner → `ingestion.task.{provider}`.
  - Connector workers: Redis token-bucket per provider, exponential backoff with jitter (3 attempts), fallback chain, then `ingestion.dlq`.
  - Bronze: raw payload to S3 with a content hash, `raw_payload` row, `*.raw` topic.
  - Normalizers: UTC timestamps, split/dividend adjustment, validation (`high ≥ low`, gaps, outliers), cross-source reconciliation by `conflictPolicy`, idempotent upserts on natural keys.
  - News enricher: dedupe hash, symbol tagging, FinBERT sentiment, `sentiment_daily` refresh.
  - Job progress on `ingestion.job.status`; errors in `ingestion_error`.
- Schedules: `/v1/ingestion/schedules` and a scheduler service (cron with time zone).
- Provider webhook endpoint with HMAC verification.
- Backfill the seed universe (5 years daily).

**Tests:** adapter contract tests against recorded fixtures (VCR-style), normalizer property tests (adjustment, time zones), an end-to-end job on the compose stack, DLQ and fallback tests with a faulty fake provider.

**Exit:** a scheduled nightly job keeps the seed universe fresh within the SLA in `ARCHITECTURE.md` §2; failed tasks are visible and replayable.

### Phase 2: Read APIs and the trade-plan engine (≈3 weeks)

**Goal:** stored data is queryable, and the deterministic trade-plan service works with no LLM involved.

- Read endpoints: instruments search, bars, quote, quotes batch, corporate actions, statements, metrics, estimates, filings, news search, sentiment series, indicator series.
- Indicator library (`pandas-ta` / TA-Lib) with a cache in `indicator_value`. Support/resistance, swing points and pattern detection as plain functions; these are reused by `technicals-mcp` in Phase 3.
- **Trade-plan engine** (`ARCHITECTURE.md` §5) as a pure library:
  - Entry strategies (5), stop methods (6, `composite` default with the [1, 3]·ATR clamp), targets with resistance snapping, scale-out, chandelier trailing stop, time stop, invalidation.
  - Quality gates: weighted reward:risk, EV_R, `actionable` and `warnings`.
  - Position sizing: risk budget, max position, liquidity cap, `cappedBy`.
  - Long and short mirrored.
- `POST /v1/trade-plans/compute` (stateless calculator), 422 when there is not enough history.
- `GET/PUT /v1/me`, `/v1/me/preferences` (needed by the UI shell).
- Authentication: JWT validation against the IdP, role checks (viewer/analyst/admin) on every endpoint.
- **Web, UI step 1:** Vite app, shell, OIDC login, Orval hooks and MSW mocks, Storybook.

**Tests:** the §5.5 worked example as a golden test (exact values), property tests (stop always on the correct side of entry, shares never exceed any cap, R > 0), short-side mirror tests, one test per entry/stop method.

**Exit:** the calculator endpoint reproduces the worked example; the UI shell signs in and renders mocked pages.

### Phase 3: MCP servers (≈3 weeks)

**Goal:** all agent tools exist, are read-only, logged and access-controlled.

- Five servers with FastMCP over streamable HTTP: `market-data-mcp`, `technicals-mcp`, `fundamentals-mcp`, `news-sentiment-mcp`, `risk-mcp`, plus `tradeplan-mcp` wrapping the Phase 2 engine (same code as `computeTradePlan`).
- Every tool: `readOnlyHint: true`, JSON input and output schemas, bounded output size, news and filing text returned as quoted data.
- Fundamentals tools need new derived code: Piotroski F, Altman Z, peer percentiles, a DCF with sensitivity.
- Risk tools: realized vol, beta, ATR%, max drawdown, ADV and spread, event calendar, portfolio correlation.
- Auth between orchestrator and servers (OAuth or mTLS) with per-agent scopes; `tools/list` filtered by `allowedTools`.
- Tool-call audit: every call emits `agent.toolcall.log` and lands in `tool_call_log` with a SHA-256 result digest.
- Admin endpoints: `/v1/mcp/servers` (register, discover via `tools/list`), `/v1/mcp/servers/{id}/tools`, `/v1/agents` list/update; seed `agent_definition`.
- **Web, UI steps 2–3:** `PriceChart` with level overlays and `TradePlanCard` in Storybook; Calculator page against the live compute endpoint.

**Tests:** one contract test per tool (schema, deterministic output on a fixed dataset), a scope test (an agent cannot call a tool it was not granted), an audit test (every call is logged).

**Exit:** an MCP client can call every tool against real seed data; the calculator page works end to end.

### Phase 4: Agents, orchestrator and consolidation (≈5 weeks)

**Goal:** `POST /v1/analysis/runs` produces agent results and a consolidated signal for a batch of symbols.

- **Agent runtime:** consumes `agent.task.dispatched.{agentType}`, runs an LLM tool-use loop with an MCP client session, respects `maxToolCalls` and `deadline`, validates output against `AgentResult` (up to 2 retries), publishes `agent.result.completed`, records model, prompt version, tokens and duration.
- **Prompts** for technical, fundamental, sentiment and risk agents, versioned in the repo; `prompt_version` stamped on every result. Each prompt is told to interpret tool numbers, never compute its own.
- **Orchestrator** (Temporal workflow per run): DataCheck → optional ingestion (wait on `parentRunId`) → fan-out per symbol × agent → barrier with quorum and the 90 s / 5 min timeouts → consolidation → planning. Publishes `analysis.run.status` at each stage. Cancellation supported.
- **Consolidation** (pure code, `ARCHITECTURE.md` §4): effective weights with freshness decay, composite S, agreement A, coverage K, confidence C, action mapping, demotion when C < 0.5, conflict cap when A < 0.4, vetoes (incl. the risk-required rule from §2.2 item 15). Identity calibrator for now (§2.2 item 16).
- **Synthesizer** LLM step that writes thesis, risks and rationale from the numbers; a check that it did not change S, C or the action.
- REST: create/list/get/cancel runs, `getAgentResult`, `getRunTrace` (from OTel spans), completion callback to `callbackUrl`.
- Token and cost metrics per run.

**Tests:** consolidation unit tests (table cases incl. vetoes, conflicts, missing agents), orchestrator tests with stub agents (timeouts, quorum failure, ingestion wait), agent evals on a fixed golden set of symbols and dates (schema validity, tool-use discipline, no invented numbers), prompt-injection tests with hostile news text.

**Exit:** a 50-symbol swing run finishes inside 5 minutes with a full trace and audit trail.

### Phase 5: Recommendations, trade plans and realtime (≈3 weeks)

**Goal:** runs create recommendations with trade plans, people can accept or reject them, and everything streams to the browser.

- Trade-plan service consumes `analysis.consolidated` and writes `recommendation` + `trade_plan` (v1), publishes `recommendation.created` and `tradeplan.generated`. Disclaimer attached to every recommendation.
- REST: list/get recommendations (with the filter additions from §2.2 item 8), `updateRecommendationStatus` with `recommendation_status_history` and `recommendation.status.changed`, `getTradePlan`, `regenerateTradePlan` (new version, old kept).
- **WebSocket gateway** at `/v1/stream`: JWT auth, `subscribe`/`unsubscribe`/`ack`, per-connection filters (symbols, runIds, watchlistId), role-based topic access, backpressure and quote throttling.
- Live quote publisher on `marketdata.quotes.live` (D5).
- Watchlists CRUD, plus auto-analysis on a schedule (creates runs with `trigger=watchlist`).
- **Web, UI steps 4–6:** symbol workspace; WebSocket client + cache bridge; New run and live Run detail (with trace waterfall); Recommendations list and detail with Accept/Reject and Recalculate.

**Tests:** WebSocket gateway load test (connections, fan-out latency), authorization tests on topics, component tests for each page state, a first Playwright flow (start run → watch it stream → open recommendation → accept).

**Exit:** an analyst can run an analysis, watch it live, and accept the resulting recommendation in the UI.

### Phase 6: Monitoring, alerts and evaluation (≈4 weeks)

**Goal:** open plans are tracked against live prices, alerts fire, and the system measures its own track record.

- **Position monitor:** consumes live quotes, runs each plan's state machine (entry, targets with scale-out and stop to breakeven, chandelier trailing stop, time stop, invalidation, expiry, signal exit from a later run), emits `alert.triggered`, writes `alert` and `recommendation_outcome` (R-multiple, MFE, MAE). Must be idempotent and recover state after restart.
- Alerts REST: list, acknowledge (per user), bulk acknowledge; optional email notifications.
- `GET /v1/dashboard/summary` (one round trip).
- **Evaluation job** (nightly): hit rate, average R, expectancy, Brier score per agent, horizon, action, sector, prompt version and month; `GET /v1/performance/summary`. Fit the isotonic calibrator once there are enough outcomes; version it.
- **Backtest harness** on point-in-time data (`reported_at`, `published_at`, never `period_end`) for re-tuning weights. Replays agent results rather than re-running LLMs, to keep cost bounded.
- **Web, UI steps 7–9:** Dashboard, alert center (with browser notifications), watchlists, Performance page, admin pages (data sources, ingestion, agents/MCP), Settings.

**Tests:** monitor tests replaying recorded quote streams (gaps over stop, both target and stop in one bar, after-hours), look-ahead tests for the backtester, Playwright: target-hit alert reaches the UI.

**Exit:** the full loop works: run → recommendation → accept → entry → target or stop → alert → outcome → performance page.

### Phase 7: Hardening and launch readiness (≈3 weeks)

- **Security:** Kafka SASL/SCRAM over TLS, mTLS or OAuth for MCP, credential redaction in raw payload URLs, dependency and container scanning, pen test, rate limits on the public API.
- **Compliance:** immutable audit storage for runs, agent results, tool-call digests and model/prompt versions; retention policy; disclaimers on every recommendation view; human approval enforced server-side before anything reaches order execution; outcome of D9.
- **Reliability:** load test (concurrent runs, ingestion of the full universe, WebSocket fan-out), chaos tests (provider outage, Kafka broker loss, LLM provider errors), runbooks, alerting on SLAs (freshness, run duration, DLQ depth), backups and restore drill.
- **Cost controls:** per-run token budgets, provider quota dashboards, LLM spend alerts.
- **Web, UI step 10:** WCAG 2.1 AA audit, performance budgets (initial JS < 250 KB gz, LCP < 2.5 s, INP < 200 ms), full Playwright suite in CI, TradingView attribution.
- Licensed data provider live in production (Yahoo off).

**Exit:** go/no-go review against the launch checklist.

## 4. Workstreams and dependencies

| Workstream | P0 | P1 | P2 | P3 | P4 | P5 | P6 | P7 |
|---|---|---|---|---|---|---|---|---|
| Platform / infra | ■■■ | ■ | | | | ■ | | ■■■ |
| Data ingestion | ■ | ■■■ | ■ | | | ■ (quotes) | | ■ |
| Quant core (indicators, trade plan, consolidation) | | | ■■■ | ■ | ■■ | | ■■ (monitor, eval) | |
| MCP + agents | | | | ■■■ | ■■■ | | ■ | ■ |
| API / realtime | ■ | ■ | ■■ | ■ | ■■ | ■■■ | ■■ | ■ |
| Web | | | ■ | ■■ | ■ | ■■■ | ■■■ | ■■ |

Critical path: ingestion → read APIs/indicators → MCP tools → agents/orchestrator → recommendations → monitor. The trade-plan engine and the UI shell can move in parallel with ingestion if staffing allows.

## 5. Milestones

| Milestone | End of | What you can demo |
|---|---|---|
| M1 Data flowing | P1 | Nightly ingestion of the seed universe; jobs and errors visible via API |
| M2 Calculator | P3 | Trade plan for any seed symbol, drawn on the chart in the UI |
| M3 First AI recommendation | P4 | Multi-agent run with trace and consolidated signal |
| M4 Analyst workflow | P5 | Live run → recommendation → accept, all in the UI |
| M5 Closed loop | P6 | Alerts, outcomes and the performance page with real data |
| M6 Launch ready | P7 | Hardening, compliance and the go/no-go checklist done |

## 6. Testing strategy (summary)

| Layer | What | Where |
|---|---|---|
| Golden / property tests | Trade-plan engine, consolidation, indicators | Every PR |
| Contract | OpenAPI/AsyncAPI drift, schema-registry compatibility, MCP tool schemas, MSW fixtures parsed with Zod | Every PR |
| Integration | Ingestion pipeline, orchestrator with stub agents, monitor replay | Every PR (compose) |
| Agent evals | Golden symbol/date set; schema validity, tool discipline, hallucinated numbers, injection resistance; scored per prompt version | On prompt or model change, nightly |
| End-to-end | Playwright flows from `UI_SPEC.md` §7.7 | Merge to main |
| Performance / load | Run throughput, WS fan-out, frontend budgets | Pre-release |

## 7. Main risks

| Risk | Impact | Mitigation |
|---|---|---|
| Regulatory status unclear (D9) | Could block external launch | Get a legal opinion in Phase 0; keep the product internal-only until resolved |
| Data licensing / Yahoo dependence | Unusable in production | Contract a licensed provider by Phase 1; Yahoo dev-only from the start |
| LLM cost and latency at 50 symbols × 4 agents | Runs exceed 5 min or budget | Tool-result caching, token budgets per task, smaller models for sentiment, parallel fan-out |
| Agents inventing numbers | Untrustworthy output | Numbers only from tools, validator that cross-checks findings against tool results, evals |
| Calibration needs history | Confidence and EV not meaningful early | Conservative fixed mapping, label confidence "uncalibrated" in the UI until enough outcomes exist |
| Monitor correctness with live data | Wrong alerts or outcomes | Replay tests on recorded streams, idempotent state transitions, reconciliation against daily bars |
| Prompt injection via news/filings | Agent manipulation | Quoted data, read-only tools, scope enforcement, injection test set |

## 8. Next steps

1. Settle the open decisions D4–D9 before the phase each one blocks.
2. Confirm team size and start date, then turn phases into tickets.

## 9. Progress

### Phase 0: Foundations (in progress)

| Item | Status | Where |
|---|---|---|
| Spec consistency fixes (§2.2) | Done, validated | `specs/` |
| Monorepo layout, specs in `/specs` | Done | repo root |
| Python backend package, lint config | Done | `backend/pyproject.toml` |
| RFC 9457 problem responses | Done, tested | `backend/src/advisor/common/problems.py` |
| CloudEvents envelope for Kafka (with `traceparent`) | Done, tested | `backend/src/advisor/common/cloudevents.py` |
| Signed opaque pagination cursors | Done, tested | `backend/src/advisor/common/pagination.py` |
| `GET /v1/health` with dependency checks | Done, tested | `backend/src/advisor/api/` |
| REST contract models generated from `openapi.yaml`, drift check | Done | `scripts/gen_contracts.py`, `backend/src/advisor/contracts/rest.py` |
| Spec validation and cross-checks | Done | `scripts/validate_specs.py` |
| Alembic migrations (0001 = `schema.sql`) | Done: applied to a fresh TimescaleDB in CI, hypertables verified | `backend/migrations/` |
| Local stack (Postgres/Timescale, Kafka, Schema Registry, Redis, MinIO, Temporal, Keycloak, Vault, Jaeger, API) | Written; **not yet run** | `infra/docker-compose.yml` |
| Git repository and remote | Done | https://github.com/vahxa-ai/vahxa-trade-alerts |
| CI (lint, specs, contract drift, tests, AsyncAPI, migrations on TimescaleDB) | Done: green on `main` | `.github/workflows/ci.yml` |
| Kafka producer/consumer wrappers: topic registry checked against `asyncapi.yaml`, CloudEvent publisher (idempotent producer, `acks=all`, key required), at-least-once consumer (commit after handling, retries with full-jitter backoff, `on_exhausted` for DLQ messages such as `IngestionFailed`) | Done; unit tests with fakes, integration tests on a real broker in CI (`kafka` job) | `backend/src/advisor/messaging/` |
| Kafka topic provisioning (partitions, retention; compose has auto-create off) | To do | |
| Schema Registry for event payloads | To do, with the event models | |
| Idempotency-Key middleware: per caller, 24 h, replay with `Idempotent-Replayed`, 422 on reuse with another request, 409 while running, response stored before it is sent, 5xx/408/409/425/429 not stored, abandoned attempts taken over after 60 s | Done; Postgres store tested in CI | `backend/src/advisor/api/idempotency.py`, migration `0002` (`idempotency_record`) |
| Purge expired `idempotency_record` rows (expired rows are already ignored and replaced) | To do, with the scheduler | |
| OpenTelemetry setup and export | To do | |
| Event models from `asyncapi.yaml` (Python and TypeScript) | To do | |

Exit criteria still to show: `docker compose up` gives a healthy stack (needs a machine with Docker).

### Phase 2 (pulled forward): trade-plan engine

The engine needs no infrastructure, so it was built ahead of Phases 1–2.

| Item | Status | Where |
|---|---|---|
| Engine: 5 entry strategies, default selection, 6 stop methods, targets with snapping, scale-out, trailing and time stops, invalidation | Done | `backend/src/advisor/tradeplan/engine.py` |
| Quality gates (reward:risk, EV with cold-start p), warnings, `actionable` | Done | same |
| Position sizing (risk budget, max position, liquidity, risk modifier) | Done | same |
| Tick-size rounding rules | Done | `rounding.py`; spec in `ARCHITECTURE.md` §5.6 |
| Mapping to and from the REST contract | Done | `contract.py` |
| Tests: §5.5 golden example, one test per rule, property tests (invariants, long/short mirror) | Done (50 tests) | `backend/tests/tradeplan/` |
| Spec updated with every rule the engine had to pin down | Done | `ARCHITECTURE.md` §5, `openapi.yaml` `TradePlanParams`, `UI_SPEC.md` mockups |
| `POST /v1/trade-plans/compute` | To do: the indicator library now builds the engine's inputs from bars; what remains is reading stored bars (needs the database layer) | |
| Exchange holiday calendar for entry expiry and time stops | Done (see below) | |

### Phase 2 (pulled forward): indicator library

| Item | Status | Where |
|---|---|---|
| SMA, EMA, RSI, ATR, true range, OBV (exact match with TA-Lib) | Done | `backend/src/advisor/indicators/core.py` |
| ADX/+DI/−DI and MACD (match TA-Lib after warm-up) | Done | same |
| Daily-return volatility (σ for volatility stops), ADV via SMA of volume | Done | same |
| Swing points and support/resistance levels (clustered, strongest first) | Done | `levels.py` |
| Named series for `getIndicatorSeries` (`ema_20`, `macd`, `adx_14`, …) | Done | `registry.py` |
| Market context for the engine: ATR, EMA20, levels, swings, trend, consolidation, σ, ADV | Done | `context.py` |
| Tests: TA-Lib cross-checks over several random series, hand-computed cases, levels on constructed price paths, bars → context → plan end to end | Done (40 tests) | `backend/tests/indicators/` |
| `indicator_value` cache writes, relative strength vs. benchmark, pattern detection | To do (with `technicals-mcp`, Phase 3) | |

### Phase 2 (pulled forward): database layer for stored bars

| Item | Status | Where |
|---|---|---|
| Async engine per process (psycopg), connection-per-request dependency, health check through it | Done | `backend/src/advisor/db/engine.py`, `api/main.py` |
| Query-side table definitions, drift test against `schema.sql` | Done | `db/tables.py` |
| Bar repository: read by range / first N / latest N, dividend-adjusted or as traded; instrument lookup | Done | `marketdata/repository.py` |
| Idempotent upsert reporting inserted / updated / unchanged (unchanged rows are not rewritten) | Done | same |
| Stored bars → engine market context (`load_market_context`) | Done | `marketdata/context.py` |
| Price convention: OHLC split-adjusted, `adj_close` dividend-adjusted | Decided, documented | `schema.sql`, `openapi.yaml` (`adjusted`) |
| Integration tests on a fresh migrated TimescaleDB per session, rolled back per test | Written; run in CI only (no local Postgres) | `backend/tests/db/` |
| CI on every branch push; database job runs migrations and integration tests, and fails rather than skips | Done | `.github/workflows/ci.yml` |
| `GET …/bars`, `GET …/indicators`, `POST /v1/trade-plans/compute` endpoints | Done (see below) | |

### Phase 2 (pulled forward): authentication and first endpoints

| Item | Status | Where |
|---|---|---|
| Role matrix: `x-required-role` on every operation (from UI_SPEC §1–2), 401 on all bearer operations, new `Forbidden` (403) response | Done | `specs/openapi.yaml` |
| OIDC access-token validation: signature via JWKS (discovery or explicit URL), issuer, audience, lifetime with 30 s leeway, asymmetric algorithms only, ID/refresh tokens refused | Done | `backend/src/advisor/api/auth.py` |
| JWKS cache: 1 h TTL, refetch on unknown key at most once a minute, keeps old keys if the IdP is down | Done | same |
| Hierarchical roles (admin ⊃ analyst ⊃ viewer), `require(role)` dependency; 401 / 403 / 503 as problem+json | Done | same |
| Test that every implemented route enforces the spec's role, and that every bearer operation declares one | Done | `backend/tests/api/test_auth.py` |
| `GET /v1/me` (no preferences yet) | Done | `api/me.py` |
| `GET /v1/market-data/{symbol}/bars` | Done | `api/market_data.py` |
| `GET /v1/market-data/{symbol}/indicators`: up to 400 warm-up bars so values match full history; nulls inside warm-up; at most 5,000 points | Done | same |
| `POST /v1/trade-plans/compute` (last stored close as price; no confidence, so no EV gate) | Done | `api/trade_plans.py` |
| Symbols are case-insensitive (upper-cased) | Decided | same |
| Keycloak dev realm (roles, web + CLI clients with `advisor-api` audience, one user per role) and compose wiring | Written; **not yet run** | `infra/keycloak/`, `infra/docker-compose.yml` |
| Stale-data warning on computed plans | Done (see below) | |
| `vwap` in `getBars`; API-key (`X-API-Key`) authentication for service clients | To do | |

### Phase 2 (pulled forward): exchange calendar

| Item | Status | Where |
|---|---|---|
| Session model: sessions, next/previous, add N sessions, open/close in UTC (DST-aware), last completed session, sessions missing | Done | `backend/src/advisor/calendars/base.py` |
| NYSE rules (also Nasdaq and other US venues): 10 holidays with observance rules, early closes, special closures since 2001; valid 2000-2099 | Done; identical to `exchange_calendars` on every session 2000-2030, open and close times included | `calendars/xnys.py` |
| Crypto every day; FX and unmodelled exchanges weekdays (flagged approximate) | Done | `calendars/__init__.py` (`calendar_for`) |
| Engine: entry expires at the close of the Nth session; time-stop earnings window in sessions; `stale_data` warning (informational) when a completed session is missing | Done | `tradeplan/engine.py` |
| Calendar chosen from the instrument's exchange and asset class | Done | `marketdata/context.py` |
| Other exchanges (LSE, TSX, ...); future special closures must be added when announced | To do when needed | |
