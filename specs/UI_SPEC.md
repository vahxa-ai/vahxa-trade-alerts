# Investment Advisory Platform: React UI Specification

Companion to `openapi.yaml` (REST), `asyncapi.yaml` (live events over the `/v1/stream` WebSocket), `schema.sql` and `ARCHITECTURE.md`.

## 1. Goals and users

| Role | Can do |
|---|---|
| **viewer** | Read dashboards, recommendations, symbols, runs and performance |
| **analyst** | Everything a viewer can, plus: start analysis runs, accept or reject recommendations, edit trade plans, manage watchlists, use the calculator |
| **admin** | Everything an analyst can, plus: data sources, ingestion jobs and schedules, agents and MCP servers |

Design principles:

1. **Show why, not just what.** Every recommendation can be traced from the verdict to each agent's contribution, then to its key findings, then to the raw tool calls.
2. **Live by default.** Runs, alerts and open positions update through the WebSocket without a page refresh.
3. **Price levels on the chart.** Entry zone, stop and targets are always drawn on the price chart, never only shown as numbers.
4. **Never rely on color alone.** Bullish and bearish states also use an icon and a text label (▲ Buy / ▼ Sell / ● Hold).
5. **A disclaimer on every page** that shows a recommendation or a trade plan.

## 2. Tech stack

| Concern | Choice | Why |
|---|---|---|
| Framework | React 18 + TypeScript (strict) + Vite | Fast builds; a single-page app suits an authenticated tool |
| Routing | React Router v6 (data routers, lazy routes) | Code splitting per page, route guards |
| Server state | TanStack Query v5 | Caching, retries, background refresh; WebSocket events update the cache |
| Client state | Zustand | Small: UI preferences, the WebSocket connection, selected chart settings |
| API client | **Orval**, generated from `openapi.yaml` | Typed hooks (`useGetRecommendation`) and MSW mocks from one source |
| Event types | `asyncapi generate models` (TypeScript) | Typed WebSocket payloads |
| UI kit | Tailwind CSS + shadcn/ui (Radix) | Accessible primitives you own the code for |
| Tables | TanStack Table + TanStack Virtual | Sorting, filtering, column pinning, virtualization for big lists |
| Price charts | TradingView Lightweight Charts | Candlesticks, overlays, price lines, markers. Apache-2.0, but its license requires attribution. |
| Other charts | Recharts | Bars, lines, the calibration plot, waterfalls |
| Forms | React Hook Form + Zod (schemas generated from OpenAPI with `orval --zod`) | Same validation rules as the backend |
| Auth | OIDC Authorization Code + PKCE (`oidc-client-ts`) | Tokens in memory, silent renew |
| Dates and numbers | `date-fns-tz`, `Intl.NumberFormat` | Market time zone vs. user time zone |
| Testing | Vitest + React Testing Library, MSW, Playwright, Storybook | Unit, integration, end-to-end and visual tests |

## 3. App shell and navigation

```
┌───────────────────────────────────────────────────────────────────────────────┐
│ ◆ Advisor   [⌘K Search symbol…]          Market: ● Open 14:32 ET   🔔3   (JD) ▾ │
├──────────────┬────────────────────────────────────────────────────────────────┤
│ ▣ Dashboard  │                                                                │
│ ★ Recommend. │                       <page outlet>                            │
│ ⚡ Analysis   │                                                                │
│ ◎ Watchlists │                                                                │
│ 🔔 Alerts     │                                                                │
│ ∑ Calculator │                                                                │
│ 📈 Performance│                                                                │
│ ── Admin ──  │                                                                │
│ ⛁ Data       │                                                                │
│ ⇄ Ingestion  │                                                                │
│ 🤖 Agents/MCP │                                                                │
│ ⚙ Settings   │                                                                │
├──────────────┴────────────────────────────────────────────────────────────────┤
│ Informational only, not investment advice.           WS ● connected  v1.0.0  │
└───────────────────────────────────────────────────────────────────────────────┘
```

- **Global search** (⌘K): `GET /v1/instruments?q=` with a 200 ms debounce. Selecting a result opens `/symbols/:symbol`.
- **Bell icon:** the unread count comes from `DashboardSummary.counts.unacknowledgedAlerts`, plus a live increment on `alert.triggered`. Clicking it opens a drawer with the latest 20 alerts.
- **Market status** comes from `Quote.marketState` of SPY, refreshed every 60 s.
- **WebSocket indicator:** connected, reconnecting or offline. When offline, pages fall back to polling every 30 s.
- **Admin section:** hidden unless the user has the `admin` role. Its routes are guarded as well.

## 4. Route map

| Route | Page | Min. role |
|---|---|---|
| `/login`, `/auth/callback` | Sign in (OIDC redirect) | none |
| `/` | Dashboard | viewer |
| `/recommendations` | Recommendations list | viewer |
| `/recommendations/:id` | Recommendation detail | viewer |
| `/symbols/:symbol` | Symbol workspace (tabs: overview, chart, fundamentals, news, history) | viewer |
| `/analysis` | Analysis runs list | viewer |
| `/analysis/new` | New analysis run | analyst |
| `/analysis/:runId` | Run detail (live) | viewer |
| `/analysis/:runId/trace` | Run trace (waterfall) | analyst |
| `/watchlists`, `/watchlists/:id` | Watchlists | viewer (editing: analyst) |
| `/alerts` | Alert center | viewer |
| `/calculator` | Trade-plan calculator | analyst |
| `/performance` | Track record and calibration | viewer |
| `/admin/data-sources`, `/admin/data-sources/:id` | Data sources | admin |
| `/admin/ingestion`, `/admin/ingestion/jobs/:jobId` | Ingestion jobs and schedules | admin |
| `/admin/agents` | Agents and MCP servers | admin |
| `/settings` | Preferences and risk profile | viewer |
| `*` | 404 | none |

URL query strings hold all filters, sorting and tabs (for example `/recommendations?action=buy,strong_buy&minConfidence=0.6&sort=-createdAt`), so every view can be shared as a link.

## 5. Page specifications

The **Data** column under each page names the `operationId`s from `openapi.yaml` and the WebSocket topics from `asyncapi.yaml`.

### 5.1 Dashboard (`/`)

```
┌──────────────┬──────────────┬──────────────┬──────────────┐
│ Proposed  12 │ Active     5 │ Alerts    3  │ 30d: 58% hit │
│              │ +1.4R open   │ unread       │ +0.42R exp.  │
└──────────────┴──────────────┴──────────────┴──────────────┘
┌─ Open positions ──────────────────────────────────────────┐
│ Sym  Dir  Entry   Last    Stop    Next T   uR    progress │
│ NVDA ▲L   98.00  101.20  95.18   102.24  +1.13  ███████░  │
│ MSFT ▲L  412.50  409.10 401.00   430.00  -0.30  ██░░░░░░  │
└───────────────────────────────────────────────────────────┘
┌─ Top new recommendations ─────────┐┌─ Live activity ───────┐
│ AAPL ▲ Strong buy  0.78  swing  → ││ 14:31 NVDA target T1  │
│ AMD  ▲ Buy         0.66  swing  → ││ 14:20 Run #a1f done   │
│ XOM  ▼ Sell        0.61  position→││ 14:02 TSLA stop hit   │
└───────────────────────────────────┘└───────────────────────┘
┌─ Recent runs ─────────────────────┐┌─ Data health ─────────┐
│ #a1f  3 symbols  ✓ 2m14s          ││ Polygon   ● healthy   │
│ #9c2  50 symbols ⟳ agents 32/50   ││ FMP       ● healthy   │
└───────────────────────────────────┘│ NewsAPI   ▲ degraded  │
                                     └───────────────────────┘
```

| Item | Detail |
|---|---|
| Data | `getDashboardSummary` (refetch 60 s); WebSocket: `marketdata.quotes.live` (open-position symbols), `alert.triggered`, `analysis.run.status`, `recommendation.created` |
| Components | `KpiTile`, `OpenPositionsTable` with an `RProgressBar` (stop → entry → T1 → T2), `RecommendationMiniCard`, `ActivityFeed`, `RunStatusRow`, `HealthBadge` |
| Behavior | Live quotes update `lastPrice` and `unrealizedR` in place, with a short flash on change. New recommendations go to the top with a "new" badge. The data health panel is shown to admins only. |
| Empty state | "No recommendations yet". **Run your first analysis** opens `/analysis/new`. |

### 5.2 Recommendations list (`/recommendations`)

| Item | Detail |
|---|---|
| Data | `listRecommendations` (cursor pagination, infinite scroll); WebSocket: `recommendation.created`, `recommendation.status.changed` |
| Filters | Symbol, action (multi-select), status (multi-select), horizon, minimum confidence (slider), date range, sector. Sorting uses the `sort` parameter (default `-createdAt`). |
| Columns | Symbol, action badge, confidence (bar plus %), composite score (diverging bar −1…+1), horizon, price at recommendation, entry, stop, T1, reward:risk, status, created, result (R if closed) |
| Row actions | Open; Accept or Reject (analyst, with a confirmation dialog); Copy link |
| Bulk | Select rows, then Export CSV or Add to watchlist |
| States | Skeleton rows while loading; an empty state with a reset-filters link; an inline error with Retry |

### 5.3 Recommendation detail (`/recommendations/:id`), the core page

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ NVDA · NVIDIA Corp            ▲ BUY   Confidence 72%   Score +0.41   Swing   │
│ Proposed 2026-12-15 16:05 ET · valid until 12-22 · Run #a1f  [Accept][Reject]│
├───────────────────────────────────────────────────┬──────────────────────────┤
│  Price chart (1D) ─ candles + EMA20/50/200         │  TRADE PLAN  v1  ✓ actionable
│                                                   │  Entry   pullback · limit │
│   ── T2 105.25 ─────────────────── (green dashed) │          98.00 (97.38–98.63)
│   ── T1 102.24 ─────────────────── (green dashed) │  Stop    95.18 (composite,│
│   ░░ entry zone 97.38–98.63 ░░░░ (shaded band)    │          1.13 ATR, -2.9%) │
│   ── STOP 95.18 ────────────────── (red solid)    │  T1  102.24 1.5R  sell 50%│
│   ▼ recommendation marker                         │  T2  105.25 2.57R sell 50%│
│  [1D|1W|1H]  [+ indicator]  volume / RSI panes    │  Trail  chandelier 3·ATR @+1R
│                                                   │  Time stop 10 days        │
│                                                   │  R:R 2.03 · EV +0.67R     │
│                                                   │  Size 102 sh · $9,996     │
│                                                   │       risk $288 (cap: max │
│                                                   │       position)           │
│                                                   │  Invalidation: close <95.18
│                                                   │  [Recalculate…] [Copy]    │
├───────────────────────────────────────────────────┴──────────────────────────┤
│ CONSOLIDATION  agreement 0.78                                                │
│   Technical   w .45 ████████░░  +0.48  conf .72                              │
│   Fundamental w .30 █████░░░░░  +0.31  conf .65                              │
│   Sentiment   w .25 ██░░░░░░░░  +0.12  conf .51                              │
│   Risk        ✓ no veto · size modifier 1.0                                  │
│   Conflicts: none   Vetoes: none                                             │
├──────────────────────────────────────────────────────────────────────────────┤
│ [Thesis] [Agents] [Risks & catalysts] [Performance] [History]                │
│  Thesis: …synthesized text…                                                  │
│  Agents ▸ Technical (expand) → key findings table, levels, tool calls (n=7)  │
└──────────────────────────────────────────────────────────────────────────────┘
  ⚠ Informational only, not investment advice.
```

| Item | Detail |
|---|---|
| Data | `getRecommendation`, `getTradePlan`, `getBars` (lookback depends on horizon), `getIndicatorSeries`, `getAnalysisRun` (agent results), `getRecommendationPerformance` (if accepted or active); WebSocket: `marketdata.quotes.live` (this symbol), `alert.triggered` and `recommendation.status.changed` (this id), `tradeplan.generated` (new version) |
| Chart overlays | Entry zone as a shaded band; stop as a red solid price line; targets as green dashed lines; trailing stop as an amber line that moves live; markers for the recommendation, entry fill, target hits and exit; ATR band (optional) |
| Components | `RecommendationHeader`, `PriceChart` (Lightweight Charts wrapper with `levels` and `markers` props), `TradePlanCard`, `ConsolidationBreakdown` (horizontal bars for weight × score, plus confidence dots), `AgentResultAccordion` → `KeyFindingsTable`, `LevelsList`, `ToolCallList`; `CatalystTimeline`; `PerformancePanel` (R-multiple, MFE/MAE, equity path); `PlanVersionSelector` |
| Actions | **Accept** or **Reject** (only while `proposed`): `updateRecommendationStatus`, with a required note on reject. **Close** (while `accepted` or `active`). Only accepted recommendations are tracked live and raise alerts. **Recalculate…** opens a drawer with `TradePlanParams` (entry strategy, stop method, ATR multiplier, R-multiples, risk %), calls `regenerateTradePlan`, previews it as a ghost overlay on the chart, then saves it as a new version. |
| States | When `consolidated.calibrated` is false, the confidence carries an "uncalibrated" label with a tooltip. `actionable=false` shows a yellow banner listing `warnings`. `hold` or a veto hides the trade-plan card and shows an explanation. An expired recommendation is greyed out with an "Expired" stamp. |

### 5.4 Symbol workspace (`/symbols/:symbol`)

Header: name, exchange, sector, last price and change (live), market cap, next earnings date, and a **Run analysis** button (analyst) that opens a prefilled run form.

| Tab | Content | Data |
|---|---|---|
| Overview | Latest recommendation card, a mini chart, key metrics grid, sentiment gauge, upcoming events | `getInstrument`, `getQuote`, `listRecommendations?symbol=&limit=1`, `getKeyMetrics`, `getCorporateActions` |
| Chart | Full chart with an interval switcher (1m … 1mo), indicator picker (overlays and panes), drawn support/resistance levels from the latest technical result, and past recommendation markers you can click | `getBars`, `getIndicatorSeries`, `getAgentResult(technical)`; WebSocket quotes |
| Fundamentals | Statement tables (annual/quarterly toggle, 8 periods, YoY highlighting); valuation/profitability/growth/health cards with sector percentile; estimates and revisions; price-target range bar; filings list | `getFinancialStatements`, `getKeyMetrics`, `getAnalystEstimates`, `listFilings` |
| News & sentiment | Sentiment time series (bars for article volume, a line for weighted score), and a news list with sentiment chips, topic filters and a materiality badge, which streams new items | `getSentimentTimeseries`, `searchNews`; WebSocket `news.enriched` (this symbol) |
| History | Timeline of past recommendations with their outcome (R) and links to runs | `listRecommendations?symbol=`, `listAnalysisRuns?symbol=` |

### 5.5 Analysis runs list (`/analysis`)

Table columns: run id, symbols (chips, then "+N"), horizon, agents, stage/status, duration, recommendations created, tokens and cost, started by, created. Filters: status, symbol, date. Live rows update from `analysis.run.status`. Data: `listAnalysisRuns`.

### 5.6 New analysis run (`/analysis/new`)

The form uses React Hook Form with a Zod schema from `AnalysisRunCreate`:

| Field | Input |
|---|---|
| Symbols | Multi-symbol input with autocomplete (`searchInstruments`), paste a comma list, or "from watchlist" |
| Horizon | Segmented control |
| Agents | Checkboxes, defaulting to all four |
| Advanced (collapsed) | Agent weight sliders (normalized live so they sum to 100%), `refreshData` toggle |
| Risk profile | Prefilled from `/v1/me/preferences`, editable |
| Trade-plan params | Collapsed section |

Submitting calls `createAnalysisRun` with an `Idempotency-Key` (a UUID generated when the form mounts) and then redirects to `/analysis/:runId`.

### 5.7 Run detail, live (`/analysis/:runId`)

```
Run #a1f · NVDA, AMD, AAPL · swing                     [Cancel run]
●──────●──────●──────◉──────○──────○
data   ingest dispatch agents consol. plan        elapsed 01:12

┌─ NVDA ───────────────────────────────────────────────────────────┐
│ Technical   ✓ ▲ +0.48 (72%)  7 tools · 18s                         │
│ Fundamental ✓ ▲ +0.31 (65%)  5 tools · 24s                         │
│ Sentiment   ⟳ running…       3 tools so far                       │
│ Risk        ✓ no veto                                             │
│ ─ consolidated: pending                                           │
└───────────────────────────────────────────────────────────────────┘
┌─ AMD ─ … ┐ ┌─ AAPL ─ … ┐
```

| Item | Detail |
|---|---|
| Data | `getAnalysisRun` for the initial state; WebSocket `analysis.run.status` and `agent.result.completed` filtered by `runIds=[runId]` |
| Components | `StageStepper`, `SymbolRunCard` → `AgentStatusRow` (expands to the full `AgentResult`), `ConsolidatedSignalCard`, and on completion links to the created recommendations |
| Behavior | Status moves pending → running → done or failed, with a timer for each agent. Agents that time out show "missing (quorum)". When the run is done, a toast offers **View N recommendations**. |
| Trace (`/trace`) | `getRunTrace` drawn as a waterfall (orchestrator → agents → tool calls and LLM calls) with durations. Clicking a span shows its attributes: tool arguments, result digest, tokens. |

### 5.8 Watchlists (`/watchlists`, `/watchlists/:id`)

- A list of watchlists on the left and the selected watchlist's table on the right. Columns: symbol, last, change %, latest recommendation (badge and age), sentiment 7d, next earnings.
- The edit drawer covers the name and symbols, plus the auto-analysis schedule (cron with a friendly picker: "Weekdays at 16:30 ET"), its horizon, and which actions to notify on.
- Data: `listWatchlists`, `getWatchlist`, `createWatchlist`, `replaceWatchlist`, `deleteWatchlist`, `getQuotesBatch` (polled every 15 s while the market is open, or live from WebSocket quotes).

### 5.9 Alert center (`/alerts`)

- A timeline grouped by day, with an icon per `kind`: entry ◆, target ✓, stop ✕, trail ↗, expired ⧖, invalidated ⊘.
- Filters: symbol, kind, unread only.
- Actions: acknowledge one (`acknowledgeAlert`) or all / the selected ones (`acknowledgeAlerts`), and open the related recommendation. Acknowledgement is per user.
- Live: new alerts arrive at the top from `alert.triggered`. If the user allows it, the browser `Notification` API also fires.
- Data: `listAlerts`.

### 5.10 Trade-plan calculator (`/calculator`)

- **Left side, inputs:**
  - Symbol and direction
  - Horizon and entry strategy
  - Stop method and its parameters
  - R-multiples, risk %, equity and max position %
- **Right side, live result:** the `TradePlanCard` plus the chart with level overlays.
- The result updates 300 ms after the user stops typing, through `computeTradePlan`, using the `keepPreviousData` option so the chart doesn't flicker. A **422** response (for example, not enough price history) shows an inline message.
- **Save as recommendation** is deliberately not offered. The calculator is a sandbox.

### 5.11 Performance (`/performance`)

| Panel | Visual | Data |
|---|---|---|
| KPIs | Trades, hit rate, average R, expectancy, max drawdown (R), Brier score | `getPerformanceSummary?groupBy=none` |
| Equity curve | Cumulative R line over time | `equityCurveR` |
| R distribution | Histogram | `rDistribution` |
| Calibration | Reliability plot (predicted vs. observed win rate with a diagonal reference line; point size = count) | `calibration` |
| Breakdown | Table with a group-by switch (agent, horizon, action, sector, prompt version, month) | `getPerformanceSummary?groupBy=…` |

A date-range picker and a **Live / Simulated / All** switch (`source`) control every panel. A footnote shows the sample size and warns when there are fewer than 30 trades.

### 5.12 Admin: data sources (`/admin/data-sources`)

- **Table:** name, provider, categories, priority (drag to reorder within a category, which saves through `updateDataSource`), tier, health, last success, enabled toggle.
- **Create/edit form:** provider select, then provider-specific fields. Credential fields are write-only and show "•••• set" when a value exists. Rate limits and options are also editable.
- **Test connection:** `testDataSource`, then shows latency and a message.
- **Detail view:** a usage chart (requests, errors, throttled, quota remaining) from `getDataSourceUsage`.

### 5.13 Admin: ingestion (`/admin/ingestion`)

- **Jobs tab:**
  - Table: status, data types, number of symbols, progress bar, rows inserted/updated/rejected, API calls, duration.
  - Live updates from `ingestion.job.status`.
  - **New job** form (`IngestionJobCreate`) and Cancel.
- **Job detail:** a stats header and an errors table (`listIngestionJobErrors`) with retryable badges.
- **Schedules tab:**
  - Columns: name, cron in readable form, next run, last run, enabled, "trigger analysis" flag.
  - Create, edit and pause.
- Data: `listIngestionJobs`, `createIngestionJob`, `cancelIngestionJob`, `getIngestionJob`, `listIngestionSchedules`, `createIngestionSchedule`, `updateIngestionSchedule`, `deleteIngestionSchedule`.

### 5.14 Admin: agents and MCP (`/admin/agents`)

- **Agent cards** (technical, fundamental, sentiment, risk, macro):
  - Model, prompt version and default weight (slider)
  - Timeout and maximum tool calls
  - Enabled toggle and bound tools (multi-select from discovered MCP tools)
  - Saving calls `updateAgent`
- **MCP servers table:** id, transport, URL, status, protocol version, tool count, last seen. **Register server** form. Expanding a row lists its tools with their input schema shown as a collapsible JSON tree (`listMcpTools`).
- Data: `listAgents`, `updateAgent`, `listMcpServers`, `registerMcpServer`, `listMcpTools`.

### 5.15 Settings (`/settings`)

Sections:
- **Profile** (read-only, from the identity provider)
- **Risk profile:** equity, risk per trade, max position, tolerance, allow short
- **Defaults:** horizon, chart interval, overlays and panes
- **Notifications:** in-app and email, alert kinds
- **Appearance:** theme, time zone

Data: `getCurrentUser`, `getPreferences`, `updatePreferences`.

## 6. Shared component inventory

| Component | Props (key) | Notes |
|---|---|---|
| `ActionBadge` | `action: RecommendationAction` | Icon, label and color; colorblind-safe palette |
| `ConfidenceBar` | `value: number` | 0–1 with a % label; under 0.5 the bar is hatched |
| `ScoreDiverging` | `value: number` | −1…+1 centered bar |
| `PriceChart` | `bars, overlays[], panes[], levels?: PlanLevels, markers?[], liveQuote?` | Wraps Lightweight Charts; resizes with ResizeObserver; can show a ghost plan preview |
| `TradePlanCard` | `plan: TradePlan, compact?` | Prices formatted to the instrument's tick size |
| `ConsolidationBreakdown` | `consolidated: ConsolidatedSignal` | Weight × score bars, agreement meter, vetoes and conflicts |
| `AgentResultAccordion` | `result: AgentResult` | Findings, levels, tool calls (lazy loaded) |
| `RProgressBar` | `stop, entry, last, targets[]` | Shows where price sits between stop and targets |
| `StageStepper` | `stage` | Run stages |
| `LiveBadge` | `connected` | WebSocket status |
| `DataTable<T>` | TanStack Table config | Virtualized, column visibility, CSV export, filters synced to the URL |
| `SymbolSearch` | `onSelect` | ⌘K palette |
| `Disclaimer` | none | Required on recommendation and plan views |
| `EmptyState`, `ErrorState`, `Skeletons` | none | Consistent loading, empty and error states |

## 7. Frontend architecture

### 7.1 Folder layout

```
/web
  src/
    app/            router.tsx, providers.tsx (QueryClient, Auth, Theme, WS), AppShell.tsx
    api/            generated/ (orval: hooks, types, zod, msw), client.ts (axios + auth interceptor)
    events/         generated/ (asyncapi TS models), ws.ts, useLiveTopic.ts, cacheBridge.ts
    features/
      dashboard/ recommendations/ symbols/ analysis/ watchlists/
      alerts/ calculator/ performance/ admin/ settings/
        (each: routes.tsx, pages/, components/, hooks/, *.test.tsx)
    components/     shared UI (section 6) + ui/ (shadcn)
    lib/            format.ts (price/percent/R), time.ts (ET vs local), colors.ts, permissions.ts
    stores/         uiStore.ts, wsStore.ts
  e2e/              Playwright specs
  .storybook/
```

### 7.2 REST client

- **Orval** reads `../specs/openapi.yaml` and generates React Query hooks, TypeScript types, Zod schemas and MSW handlers. `npm run gen:api` runs in CI and fails if the generated output differs from what is committed.
- **Axios interceptor:**
  - Attaches the bearer token
  - On 401, renews the token silently once, then sends the user to `/login`
  - Parses RFC 9457 errors into a `ProblemError`
  - On 429, waits for `Retry-After` and retries
- **Query defaults:** `staleTime` 30 s for reference data, 5 s for quotes, `Infinity` for completed runs and recommendations (they don't change; WebSocket events invalidate them when needed). `retry: 2`, and no retry on 4xx errors.

### 7.3 Realtime (WebSocket → Query cache)

```ts
// events/cacheBridge.ts
ws.on('recommendation.created', (rec) => {
  qc.setQueryData(['dashboard'], (d) => d && { ...d, topRecommendations: [rec, ...d.topRecommendations].slice(0, 10) });
  qc.invalidateQueries({ queryKey: ['listRecommendations'] });
});
ws.on('agent.result.completed', (r) => {
  qc.setQueryData(getGetAnalysisRunQueryKey(r.runId), (run) => run && upsertAgentResult(run, r));
});
ws.on('marketdata.quotes.live', (q) => quoteStore.set(q.symbol, q));   // high-frequency → Zustand, not Query
ws.on('alert.triggered', (a) => { toast.alert(a); qc.invalidateQueries({ queryKey: ['listAlerts'] }); });
```

- **Auth:** the access token goes in the subprotocol (`Sec-WebSocket-Protocol: advisor.v1, bearer.<JWT>`), never the URL. On token renewal, reconnect.
- **Field names** in event payloads match the REST types (`id` for the resource's own id), so the bridge can write events straight into the Query cache.
- **One connection per tab.** Pages call `useLiveTopic(topic, filter)`, which reference-counts subscriptions and sends `subscribe` / `unsubscribe` (`WsSubscribe` in `asyncapi.yaml`).
- **Reconnect** with exponential backoff (1 s up to 30 s). After reconnecting, resubscribe and refetch active queries to fill any gap.
- **Quote throttling:** keep quotes in a Zustand store and render at most 4 times per second per symbol.
- **Cross-tab:** a `BroadcastChannel` keeps alert read state in sync across tabs.

### 7.4 Auth and permissions

- OIDC with PKCE; the access token is kept in memory and the refresh token is managed by the identity provider's session.
- Roles come from `getCurrentUser`.
- `<RequireRole role="analyst">` wraps routes, and the `can(action)` helper hides buttons the user can't use.
- The backend still enforces every permission. UI checks are for convenience only.

### 7.5 Formatting rules

- **Prices** use the instrument's tick size. **Percentages** have 1–2 decimals and a sign. **R values** have 2 decimals and an "R" suffix.
- **Times:** market events in ET (for example "16:05 ET"), everything else in the user's time zone, with the full timestamp in a tooltip.
- **Colors:** bull = teal, bear = orange-red, neutral = slate. These come from design tokens with light and dark themes, and always appear with an icon.

### 7.6 Accessibility and performance

- WCAG 2.1 AA: keyboard access everywhere, visible focus, Radix primitives, `aria-live="polite"` for streamed updates. Charts have a "View as table" toggle.
- **Performance budgets:** initial JS under 250 KB gzipped (routes and charts loaded lazily), LCP under 2.5 s, INP under 200 ms. Tables over 200 rows are virtualized. Chart data is decimated beyond 5,000 bars.

### 7.7 Testing

| Layer | Tool | What |
|---|---|---|
| Unit | Vitest | Formatters, `cacheBridge` reducers, permission helpers |
| Component | RTL + MSW (generated handlers) | Each page's loading, empty, error and success states; Accept/Reject flow; calculator debounce |
| Contract | Orval drift check, Zod parse of MSW fixtures | UI types stay in sync with the API spec |
| Visual | Storybook + Chromatic (or Playwright screenshots) | `PriceChart` with plan overlays, `TradePlanCard`, badges in both themes |
| End-to-end | Playwright against docker-compose with a seeded database and a mock WebSocket feed | Start a run, watch it stream, open the recommendation, accept it, receive a target-hit alert |

## 8. Implementation order

The shell starts in Phase 2 of `IMPLEMENTATION_PLAN.md` so the UI grows alongside the backend; most pages land in Phases 5–6.

| Step | Deliverable | Depends on | Plan phase |
|---|---|---|---|
| 1 | Vite app, shell, auth, Orval codegen, MSW mocks, Storybook | `openapi.yaml` only | 2 |
| 2 | `PriceChart` with level overlays and `TradePlanCard` (Storybook, mocked data) | Trade-plan engine fixtures | 3 |
| 3 | Calculator page | `computeTradePlan` live | 3 |
| 4 | Symbol workspace (chart, fundamentals, news) | Ingestion and the indicators endpoint | 5 |
| 5 | WebSocket client and cache bridge, New run and Run detail (live) | Orchestrator plus WebSocket gateway | 5 |
| 6 | Recommendations list and detail, Accept/Reject | Recommendations persisted | 5 |
| 7 | Dashboard, alerts, watchlists | Monitor and alerts | 6 |
| 8 | Performance page | Outcomes and the evaluation job | 6 |
| 9 | Admin pages, settings | Admin endpoints | 6 |
| 10 | Accessibility audit, performance budgets, end-to-end suite in CI | none | 7 |

## 9. API additions made for the UI

These were added to `openapi.yaml` (now 49 paths, 63 operations, validated):

| Endpoint | Used by |
|---|---|
| `GET /v1/me`, `GET/PUT /v1/me/preferences` | Shell, auth guard, settings, form defaults |
| `GET /v1/dashboard/summary` | Dashboard (one request instead of 6) |
| `GET /v1/alerts`, `POST /v1/alerts/{id}/ack`, `POST /v1/alerts/ack` | Alert center, bell drawer |
| `GET /v1/watchlists/{id}` | Watchlist detail |
| Filters on `listRecommendations` (multi-value `action`/`status`, `horizon`, `sector`, `sort`) and `listAnalysisRuns` (`from`/`to`) | Recommendations list, runs list |
| `GET /v1/market-data/{symbol}/indicators` | Chart overlays and indicator panes |
| `GET /v1/performance/summary` | Performance page (KPIs, equity curve, calibration, breakdowns) |
