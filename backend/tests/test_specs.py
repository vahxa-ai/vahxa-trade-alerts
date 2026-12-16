"""Specs and migrations stay valid and consistent (runs scripts/validate_specs.py)."""

import importlib.util
from pathlib import Path

import pglast

ROOT = Path(__file__).resolve().parents[2]


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_specs_validate():
    assert _load_script("validate_specs").main() == 0


def test_initial_migration_creates_every_table_in_schema():
    def tables(path: Path) -> set[str]:
        stmts = pglast.parse_sql(path.read_text(encoding="utf-8"))
        return {
            s.stmt.relation.relname
            for s in stmts
            if type(s.stmt).__name__ == "CreateStmt"
        }

    schema = tables(ROOT / "specs" / "schema.sql")
    migrated = tables(ROOT / "backend" / "migrations" / "versions" / "0001_initial.sql")
    assert "user_preferences" in schema and "alert_ack" in schema
    # Later migrations may add tables; until then the initial migration must match the spec exactly.
    assert schema == migrated
