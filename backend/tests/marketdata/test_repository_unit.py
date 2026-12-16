"""Repository logic that needs no database."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pglast
import pytest

from advisor.db import tables
from advisor.marketdata.repository import BarRow, _validate, rows_to_bars

ROOT = Path(__file__).resolve().parents[3]
T0 = datetime(2026, 12, 14, 21, tzinfo=UTC)


def _row(i, o, h, lo, c, adj, v):
    return (T0 + timedelta(days=i), Decimal(str(o)), Decimal(str(h)), Decimal(str(lo)), Decimal(str(c)),
            None if adj is None else Decimal(str(adj)), Decimal(str(v)))


def test_rows_to_bars_as_traded():
    rows = [_row(0, 10, 11, 9, 10.5, 10.0, 1000), _row(1, 10.5, 12, 10, 11.5, 11.0, 2000)]
    b = rows_to_bars(rows, adjusted=False)
    np.testing.assert_allclose(b.close, [10.5, 11.5])
    np.testing.assert_allclose(b.volume, [1000, 2000])
    assert str(b.t[0]) == "2026-12-14T21:00:00.000000"


def test_rows_to_bars_dividend_adjusted():
    # adj_close / close = 0.95 on the first bar, no adjustment data on the second
    rows = [_row(0, 10, 11, 9, 10, 9.5, 1000), _row(1, 10.5, 12, 10, 11.5, None, 2000)]
    b = rows_to_bars(rows, adjusted=True)
    np.testing.assert_allclose([b.open[0], b.high[0], b.low[0], b.close[0]], [9.5, 10.45, 8.55, 9.5])
    np.testing.assert_allclose(b.close[1], 11.5)
    np.testing.assert_allclose(b.volume, [1000, 2000])  # dividends do not change volume


def test_rows_to_bars_empty():
    assert len(rows_to_bars([], adjusted=True)) == 0


@pytest.mark.parametrize(
    ("row", "match"),
    [
        (BarRow(datetime(2026, 1, 1), 1, 2, 1, 1, 10), "time zone"),
        (BarRow(T0, 1, 1, 2, 1, 10), "high"),
        (BarRow(T0, 0, 2, 1, 1, 10), "positive"),
        (BarRow(T0, 1, 2, 1, 1, -1), "volume"),
    ],
)
def test_bar_validation(row, match):
    with pytest.raises(ValueError, match=match):
        _validate(row)


def test_table_definitions_match_schema():
    """Every column the code queries exists in specs/schema.sql with the same nullability."""
    stmts = pglast.parse_sql((ROOT / "specs" / "schema.sql").read_text(encoding="utf-8"))
    schema: dict[str, dict[str, bool]] = {}
    for s in stmts:
        if type(s.stmt).__name__ != "CreateStmt":
            continue
        cols = {}
        for elt in s.stmt.tableElts:
            if type(elt).__name__ != "ColumnDef":
                continue
            constraints = [c.contype.name for c in (elt.constraints or ())]
            cols[elt.colname] = "CONSTR_NOTNULL" in constraints or "CONSTR_PRIMARY" in constraints
        schema[s.stmt.relation.relname] = cols
    # Table-level primary keys make their columns NOT NULL too.
    for s in stmts:
        if type(s.stmt).__name__ == "CreateStmt":
            for elt in s.stmt.tableElts:
                if type(elt).__name__ == "Constraint" and elt.contype.name == "CONSTR_PRIMARY":
                    for key in elt.keys:
                        schema[s.stmt.relation.relname][key.sval] = True

    for table in tables.metadata.tables.values():
        assert table.name in schema, f"{table.name} not in schema.sql"
        for col in table.columns:
            assert col.name in schema[table.name], f"{table.name}.{col.name} not in schema.sql"
            assert (not col.nullable) == schema[table.name][col.name], f"{table.name}.{col.name} nullability"
