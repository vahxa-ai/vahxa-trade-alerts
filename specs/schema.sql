-- Investment Advisory Platform – PostgreSQL 16 + TimescaleDB + pgvector
-- Layers: reference data → time-series (hypertables) → fundamentals/news → analysis → recommendations

CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS vector;      -- news embeddings for semantic search (optional)
CREATE EXTENSION IF NOT EXISTS pgcrypto;    -- gen_random_uuid()

-- =====================================================================
-- Enums
-- =====================================================================
CREATE TYPE job_status        AS ENUM ('queued','running','succeeded','partially_succeeded','failed','cancelled');
CREATE TYPE data_category     AS ENUM ('market_data','fundamentals','news','filings','estimates','alternative');
CREATE TYPE agent_type        AS ENUM ('technical','fundamental','sentiment','risk','macro');
CREATE TYPE signal_t          AS ENUM ('strong_sell','sell','neutral','buy','strong_buy');
CREATE TYPE rec_action        AS ENUM ('strong_buy','buy','hold','sell','strong_sell');
CREATE TYPE rec_status        AS ENUM ('proposed','accepted','rejected','active','target_hit','stopped_out','expired','closed');
CREATE TYPE direction_t       AS ENUM ('long','short');
CREATE TYPE horizon_t         AS ENUM ('intraday','swing','position','long_term');

-- =====================================================================
-- Data sources & ingestion
-- =====================================================================
CREATE TABLE data_source (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name            text NOT NULL UNIQUE,
    provider        text NOT NULL,                 -- yahoo_finance, polygon, ...
    categories      data_category[] NOT NULL,
    base_url        text,
    credential_ref  text,                          -- vault path, never the secret
    priority        int  NOT NULL DEFAULT 100,
    rate_limit_rpm  int,
    rate_limit_rpd  int,
    tier            text CHECK (tier IN ('free','paid','enterprise')),
    enabled         boolean NOT NULL DEFAULT true,
    health          text NOT NULL DEFAULT 'unknown',
    last_success_at timestamptz,
    options         jsonb NOT NULL DEFAULT '{}',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ingestion_schedule (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name             text NOT NULL,
    cron             text NOT NULL,
    timezone         text NOT NULL DEFAULT 'America/New_York',
    job_spec         jsonb NOT NULL,
    trigger_analysis boolean NOT NULL DEFAULT false,
    enabled          boolean NOT NULL DEFAULT true,
    last_run_at      timestamptz,
    next_run_at      timestamptz
);

CREATE TABLE ingestion_job (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    schedule_id     uuid REFERENCES ingestion_schedule(id) ON DELETE SET NULL,
    parent_run_id   uuid,                           -- analysis run that requested a refresh
    request         jsonb NOT NULL,
    status          job_status NOT NULL DEFAULT 'queued',
    idempotency_key text UNIQUE,
    total_tasks     int DEFAULT 0,
    completed_tasks int DEFAULT 0,
    failed_tasks    int DEFAULT 0,
    rows_inserted   bigint DEFAULT 0,
    rows_updated    bigint DEFAULT 0,
    rows_rejected   bigint DEFAULT 0,
    api_calls       int DEFAULT 0,
    created_at      timestamptz NOT NULL DEFAULT now(),
    started_at      timestamptz,
    finished_at     timestamptz
);
CREATE INDEX ON ingestion_job (status, created_at DESC);

CREATE TABLE ingestion_error (
    id          bigserial PRIMARY KEY,
    job_id      uuid NOT NULL REFERENCES ingestion_job(id) ON DELETE CASCADE,
    symbol      text,
    provider    text,
    data_type   text,
    code        text,
    message     text,
    retryable   boolean,
    occurred_at timestamptz NOT NULL DEFAULT now()
);

-- Raw (bronze) payload index; bodies live in object storage (S3/GCS)
CREATE TABLE raw_payload (
    id           bigserial PRIMARY KEY,
    provider     text NOT NULL,
    data_type    text NOT NULL,
    symbol       text,
    object_uri   text NOT NULL,
    content_hash text NOT NULL,
    fetched_at   timestamptz NOT NULL,
    UNIQUE (provider, content_hash)
);

-- Per-provider usage counters (one row per source per hour), behind GET /v1/data-sources/{id}/usage
CREATE TABLE provider_usage (
    source_id       uuid        NOT NULL REFERENCES data_source(id) ON DELETE CASCADE,
    bucket          timestamptz NOT NULL,          -- start of the hour (UTC)
    requests        int NOT NULL DEFAULT 0,
    errors          int NOT NULL DEFAULT 0,
    throttled       int NOT NULL DEFAULT 0,
    quota_remaining int,
    cost_estimate   numeric(12,4),
    PRIMARY KEY (source_id, bucket)
);
SELECT create_hypertable('provider_usage', 'bucket', chunk_time_interval => interval '30 days');

-- =====================================================================
-- Reference data
-- =====================================================================
CREATE TABLE instrument (
    symbol             text PRIMARY KEY,           -- canonical symbol
    name               text,
    asset_class        text NOT NULL,
    exchange           text,
    currency           char(3),
    country            text,
    sector             text,
    industry           text,
    isin               text,
    cusip              text,
    figi               text UNIQUE,
    shares_outstanding numeric,
    market_cap         numeric,
    tick_size          numeric(18,8) NOT NULL DEFAULT 0.01,  -- minimum price increment, used for rounding and display
    active             boolean NOT NULL DEFAULT true,
    updated_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE instrument_provider_symbol (
    symbol          text REFERENCES instrument(symbol) ON DELETE CASCADE,
    provider        text,
    provider_symbol text NOT NULL,                 -- e.g. BRK-B (Yahoo) vs BRK.B (Polygon)
    PRIMARY KEY (symbol, provider)
);

-- =====================================================================
-- Market data (hypertables)
-- =====================================================================
-- OHLC and volume are stored split-adjusted (as traded after splits); adj_close is additionally
-- dividend-adjusted. Readers wanting fully adjusted prices scale OHLC by adj_close / close.
CREATE TABLE price_bar (
    symbol    text        NOT NULL,
    interval  text        NOT NULL,               -- 1m, 5m, 1h, 1d ...
    ts        timestamptz NOT NULL,
    open      numeric(18,6) NOT NULL,
    high      numeric(18,6) NOT NULL,
    low       numeric(18,6) NOT NULL,
    close     numeric(18,6) NOT NULL,
    adj_close numeric(18,6),
    volume    numeric(20,2) NOT NULL,
    vwap      numeric(18,6),
    source    text NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol, interval, ts),
    CHECK (high >= low)
);
SELECT create_hypertable('price_bar', 'ts', chunk_time_interval => interval '30 days');
ALTER TABLE price_bar SET (timescaledb.compress, timescaledb.compress_segmentby = 'symbol, interval');
SELECT add_compression_policy('price_bar', interval '90 days');

CREATE TABLE quote (
    symbol  text        NOT NULL,
    ts      timestamptz NOT NULL,
    last    numeric(18,6),
    bid     numeric(18,6),
    ask     numeric(18,6),
    volume  numeric(20,2),
    delayed boolean,
    source  text,
    PRIMARY KEY (symbol, ts)
);
SELECT create_hypertable('quote', 'ts', chunk_time_interval => interval '1 day');
SELECT add_retention_policy('quote', interval '30 days');

-- Cached indicators written by the technicals MCP server (optional, speeds agents up)
CREATE TABLE indicator_value (
    symbol    text        NOT NULL,
    interval  text        NOT NULL,
    ts        timestamptz NOT NULL,
    name      text        NOT NULL,               -- rsi_14, macd_hist, atr_14, ema_20 ...
    value     double precision,
    PRIMARY KEY (symbol, interval, name, ts)
);
SELECT create_hypertable('indicator_value', 'ts', chunk_time_interval => interval '90 days');

CREATE TABLE corporate_action (
    id       bigserial PRIMARY KEY,
    symbol   text NOT NULL REFERENCES instrument(symbol),
    type     text NOT NULL CHECK (type IN ('split','dividend','earnings','spinoff','merger')),
    ex_date  date NOT NULL,
    pay_date date,
    ratio    numeric,
    amount   numeric,
    details  jsonb DEFAULT '{}',
    source   text,
    UNIQUE (symbol, type, ex_date)
);

-- =====================================================================
-- Fundamentals
-- =====================================================================
CREATE TABLE financial_statement (
    symbol         text NOT NULL REFERENCES instrument(symbol),
    statement      text NOT NULL CHECK (statement IN ('income','balance_sheet','cash_flow')),
    period         text NOT NULL CHECK (period IN ('annual','quarterly','ttm')),
    fiscal_year    int  NOT NULL,
    fiscal_quarter int  NOT NULL DEFAULT 0,       -- 0 for annual/ttm
    period_end     date NOT NULL,
    reported_at    timestamptz,
    currency       char(3),
    line_items     jsonb NOT NULL,                -- normalized keys: revenue, netIncome, eps, freeCashFlow ...
    source         text NOT NULL,
    ingested_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (symbol, statement, period, fiscal_year, fiscal_quarter)
);
CREATE INDEX ON financial_statement USING gin (line_items jsonb_path_ops);

CREATE TABLE key_metrics (
    symbol  text NOT NULL REFERENCES instrument(symbol),
    as_of   date NOT NULL,
    metrics jsonb NOT NULL,                       -- valuation / profitability / growth / health
    source  text,
    PRIMARY KEY (symbol, as_of)
);

CREATE TABLE analyst_estimate (
    symbol  text NOT NULL REFERENCES instrument(symbol),
    as_of   date NOT NULL,
    data    jsonb NOT NULL,
    source  text,
    PRIMARY KEY (symbol, as_of, source)
);

CREATE TABLE filing (
    accession_no text PRIMARY KEY,
    symbol       text REFERENCES instrument(symbol),
    form_type    text NOT NULL,
    filed_at     timestamptz NOT NULL,
    url          text,
    summary      text
);

-- =====================================================================
-- News & sentiment
-- =====================================================================
CREATE TABLE news_article (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dedupe_hash  text NOT NULL UNIQUE,            -- hash(normalized headline + publisher + day)
    headline     text NOT NULL,
    summary      text,
    body_uri     text,
    url          text,
    publisher    text,
    source       text NOT NULL,
    published_at timestamptz NOT NULL,
    topics       text[] DEFAULT '{}',
    materiality  text CHECK (materiality IN ('low','medium','high')),
    embedding    vector(1024),
    tsv          tsvector GENERATED ALWAYS AS (to_tsvector('english', headline || ' ' || coalesce(summary,''))) STORED,
    ingested_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON news_article (published_at DESC);
CREATE INDEX ON news_article USING gin (tsv);

CREATE TABLE news_symbol (
    article_id uuid REFERENCES news_article(id) ON DELETE CASCADE,
    symbol     text,
    relevance  real,
    sentiment_score      real CHECK (sentiment_score BETWEEN -1 AND 1),
    sentiment_label      text,
    sentiment_confidence real,
    sentiment_model      text,
    PRIMARY KEY (article_id, symbol)
);
CREATE INDEX ON news_symbol (symbol);

-- Daily sentiment rollup (refresh via job or continuous aggregate on a hypertable copy)
CREATE MATERIALIZED VIEW sentiment_daily AS
SELECT ns.symbol,
       date_trunc('day', na.published_at) AS day,
       avg(ns.sentiment_score * ns.relevance) / NULLIF(avg(ns.relevance),0) AS weighted_score,
       count(*)                                      AS article_count,
       count(*) FILTER (WHERE ns.sentiment_score > 0.2)  AS positive,
       count(*) FILTER (WHERE ns.sentiment_score < -0.2) AS negative
FROM news_symbol ns JOIN news_article na ON na.id = ns.article_id
GROUP BY 1, 2;
CREATE UNIQUE INDEX ON sentiment_daily (symbol, day);

-- =====================================================================
-- Agents, MCP and analysis runs
-- =====================================================================
CREATE TABLE mcp_server (
    id               text PRIMARY KEY,           -- technicals-mcp
    transport        text NOT NULL CHECK (transport IN ('streamable_http','stdio')),
    url              text,
    command          text,
    auth_ref         text,
    protocol_version text,
    status           text DEFAULT 'disconnected',
    last_seen_at     timestamptz
);

CREATE TABLE agent_definition (
    type            agent_type PRIMARY KEY,
    description     text,
    model           text NOT NULL,
    prompt_version  text NOT NULL,
    default_weight  real NOT NULL,
    timeout_seconds int  NOT NULL DEFAULT 90,
    max_tool_calls  int  NOT NULL DEFAULT 12,
    tools           jsonb NOT NULL DEFAULT '[]',  -- [{server, tool}]
    enabled         boolean NOT NULL DEFAULT true
);

CREATE TABLE analysis_run (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    symbols          text[] NOT NULL,
    horizon          horizon_t,
    agents           agent_type[] NOT NULL,
    agent_weights    jsonb,
    risk_profile     jsonb,
    trade_plan_params jsonb,
    trigger          text,
    requested_by     text,
    idempotency_key  text UNIQUE,
    callback_url     text,
    status           job_status NOT NULL DEFAULT 'queued',
    stage            text CHECK (stage IN ('data_check','ingesting','dispatching','agents_running','consolidating','planning','done')),
    cancel_requested_at timestamptz,
    llm_input_tokens  bigint DEFAULT 0,
    llm_output_tokens bigint DEFAULT 0,
    tool_calls       int DEFAULT 0,
    created_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz
);
CREATE INDEX ON analysis_run (status, created_at DESC);

CREATE TABLE agent_result (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id          uuid NOT NULL REFERENCES analysis_run(id) ON DELETE CASCADE,
    task_id         uuid NOT NULL,
    agent_type      agent_type NOT NULL,
    symbol          text NOT NULL,
    status          job_status NOT NULL,
    signal          signal_t,
    score           real CHECK (score BETWEEN -1 AND 1),
    confidence      real CHECK (confidence BETWEEN 0 AND 1),
    summary         text,
    key_findings    jsonb,
    levels          jsonb,
    veto            text,
    risk_modifier   real CHECK (risk_modifier BETWEEN 0.5 AND 1.0),  -- risk agent only
    data_as_of      timestamptz,
    model           text,
    prompt_version  text,
    llm_input_tokens  int,
    llm_output_tokens int,
    tool_calls      int,
    duration_ms     int,
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, agent_type, symbol)
);

CREATE TABLE tool_call_log (
    id            bigserial,
    run_id        uuid NOT NULL,
    task_id       uuid NOT NULL,
    agent_type    agent_type NOT NULL,
    server        text NOT NULL,
    tool          text NOT NULL,
    arguments     jsonb,
    result_digest text,
    is_error      boolean,
    latency_ms    int,
    at            timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (id, at)
);
SELECT create_hypertable('tool_call_log', 'at', chunk_time_interval => interval '7 days');

CREATE TABLE consolidated_signal (
    run_id          uuid NOT NULL REFERENCES analysis_run(id) ON DELETE CASCADE,
    symbol          text NOT NULL,
    composite_score real NOT NULL,
    signal          signal_t NOT NULL,
    confidence      real NOT NULL,
    agreement       real,
    contributions   jsonb NOT NULL,
    vetoes          text[] DEFAULT '{}',
    conflicts       text[] DEFAULT '{}',
    missing_agents  agent_type[] DEFAULT '{}',
    calibrated      boolean NOT NULL DEFAULT false,  -- false until the isotonic calibrator has enough outcomes
    calibrator_version text,
    rationale       text,
    PRIMARY KEY (run_id, symbol)
);

-- =====================================================================
-- Recommendations & trade plans
-- =====================================================================
CREATE TABLE recommendation (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id                  uuid REFERENCES analysis_run(id),
    symbol                  text NOT NULL REFERENCES instrument(symbol),
    action                  rec_action NOT NULL,
    direction               direction_t,
    horizon                 horizon_t,
    confidence              real NOT NULL,
    composite_score         real NOT NULL,
    thesis                  text,
    risks                   text[],
    catalysts               jsonb,
    price_at_recommendation numeric(18,6),
    status                  rec_status NOT NULL DEFAULT 'proposed',
    valid_until             timestamptz,
    data_as_of              timestamptz NOT NULL,      -- oldest input data used by any agent
    provenance              jsonb NOT NULL,            -- {models:{agent:model}, promptVersions:{agent:v}, calibratorVersion}
    created_at              timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON recommendation (symbol, created_at DESC);
CREATE INDEX ON recommendation (status) WHERE status IN ('proposed','accepted','active');

CREATE TABLE recommendation_status_history (
    id                bigserial PRIMARY KEY,
    recommendation_id uuid NOT NULL REFERENCES recommendation(id) ON DELETE CASCADE,
    from_status       rec_status,
    to_status         rec_status NOT NULL,
    reason            text,
    actor             text,
    at                timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE trade_plan (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    recommendation_id uuid REFERENCES recommendation(id) ON DELETE CASCADE,
    version           int  NOT NULL DEFAULT 1,
    symbol            text NOT NULL,
    direction         direction_t NOT NULL,
    horizon           horizon_t,
    reference_price   numeric(18,6) NOT NULL,
    entry_type        text NOT NULL,
    entry_order_type  text,
    entry_price       numeric(18,6),
    entry_zone_low    numeric(18,6),
    entry_zone_high   numeric(18,6),
    entry_trigger     text,
    entry_valid_until timestamptz,
    entry_scale_in    jsonb,                       -- [{price, fraction}] for scale_in entries
    stop_price        numeric(18,6) NOT NULL,
    stop_method       text NOT NULL,
    stop_atr_multiple real,
    targets           jsonb NOT NULL,             -- [{label, price, rMultiple, exitFraction, basis}]
    trailing_stop     jsonb,
    time_stop_days    int,
    risk_per_share    numeric(18,6),
    weighted_rr       real,
    expected_value_r  real,
    shares            int,
    notional          numeric(20,2),
    risk_amount       numeric(20,2),
    invalidation      text,
    actionable        boolean NOT NULL,
    warnings          text[] DEFAULT '{}',
    params            jsonb,
    computed_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (recommendation_id, version),
    CHECK (
      (direction = 'long'  AND stop_price < coalesce(entry_price, reference_price)) OR
      (direction = 'short' AND stop_price > coalesce(entry_price, reference_price))
    )
);

CREATE TABLE recommendation_outcome (
    recommendation_id uuid PRIMARY KEY REFERENCES recommendation(id) ON DELETE CASCADE,
    source            text NOT NULL CHECK (source IN ('live','simulated')),  -- live = position monitor (accepted); simulated = evaluation job
    entry_filled_at   timestamptz,
    entry_fill_price  numeric(18,6),
    exit_at           timestamptz,
    exit_price        numeric(18,6),
    exit_reason       text,
    return_pct        real,
    r_multiple        real,
    mfe_pct           real,
    mae_pct           real,
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE alert (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    recommendation_id uuid REFERENCES recommendation(id) ON DELETE CASCADE,
    plan_id           uuid REFERENCES trade_plan(id) ON DELETE CASCADE,
    symbol            text NOT NULL,
    kind              text NOT NULL CHECK (kind IN ('entry_triggered','entry_zone_reached','entry_expired','stop_hit','target_hit',
                                                      'trailing_stop_moved','trailing_stop_hit','time_stop','invalidated')),
    target_label      text,
    price             numeric(18,6),
    level_price       numeric(18,6),
    new_stop_price    numeric(18,6),
    at                timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON alert (at DESC);

-- Acknowledgement is per user
CREATE TABLE alert_ack (
    alert_id uuid NOT NULL REFERENCES alert(id) ON DELETE CASCADE,
    user_id  text NOT NULL,                       -- IdP subject
    at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (alert_id, user_id)
);

CREATE TABLE watchlist (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner         text NOT NULL,
    name          text NOT NULL,
    symbols       text[] NOT NULL,
    auto_analysis jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner, name)
);

-- =====================================================================
-- Users (identity and roles live in the IdP; only preferences are stored here)
-- =====================================================================
CREATE TABLE user_preferences (
    user_id    text PRIMARY KEY,                  -- IdP subject
    prefs      jsonb NOT NULL DEFAULT '{}',       -- UserPreferences (openapi.yaml)
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Idempotency-Key records: one per (caller, key). A retried POST with the same key and the same
-- request gets the stored response; a different request with the same key is refused.
CREATE TABLE idempotency_record (
    subject          text        NOT NULL,           -- IdP subject of the caller
    key              text        NOT NULL CHECK (length(key) BETWEEN 1 AND 128),
    request_hash     bytea       NOT NULL,           -- SHA-256 of method, path, query and body
    method           text        NOT NULL,
    path             text        NOT NULL,
    state            text        NOT NULL CHECK (state IN ('in_progress', 'completed')),
    response_status  int,
    response_headers jsonb,
    response_body    bytea,
    created_at       timestamptz NOT NULL DEFAULT now(),
    locked_at        timestamptz NOT NULL DEFAULT now(), -- when the current attempt started
    expires_at       timestamptz NOT NULL,
    PRIMARY KEY (subject, key)
);
CREATE INDEX idx_idempotency_record_expires ON idempotency_record (expires_at);
