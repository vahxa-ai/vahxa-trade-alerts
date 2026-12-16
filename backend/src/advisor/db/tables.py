"""SQLAlchemy Core table definitions used for queries.

The schema itself is owned by the SQL migrations (``backend/migrations``); these definitions are
not used for DDL. ``tests/marketdata/test_repository_unit.py`` checks that every table and column
here exists in ``specs/schema.sql`` with the same nullability, so the two cannot drift apart silently.
"""

from __future__ import annotations

from sqlalchemy import CHAR, Boolean, Column, DateTime, MetaData, Numeric, Table, Text

metadata = MetaData()

instrument = Table(
    "instrument",
    metadata,
    Column("symbol", Text, primary_key=True),
    Column("name", Text),
    Column("asset_class", Text, nullable=False),
    Column("exchange", Text),
    Column("currency", CHAR(3)),
    Column("sector", Text),
    Column("industry", Text),
    Column("tick_size", Numeric(18, 8), nullable=False),
    Column("active", Boolean, nullable=False),
)

# OHLC and volume are stored split-adjusted. adj_close is additionally dividend-adjusted.
price_bar = Table(
    "price_bar",
    metadata,
    Column("symbol", Text, primary_key=True),
    Column("interval", Text, primary_key=True),
    Column("ts", DateTime(timezone=True), primary_key=True),
    Column("open", Numeric(18, 6), nullable=False),
    Column("high", Numeric(18, 6), nullable=False),
    Column("low", Numeric(18, 6), nullable=False),
    Column("close", Numeric(18, 6), nullable=False),
    Column("adj_close", Numeric(18, 6)),
    Column("volume", Numeric(20, 2), nullable=False),
    Column("vwap", Numeric(18, 6)),
    Column("source", Text, nullable=False),
    Column("ingested_at", DateTime(timezone=True), nullable=False),
)
