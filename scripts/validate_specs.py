"""Validate the specs in /specs.

- openapi.yaml: full OpenAPI 3.1 validation
- asyncapi.yaml: YAML parses, and every $ref resolves (full validation: `npx @asyncapi/cli validate`, run in CI)
- schema.sql and every SQL migration: parse with the PostgreSQL parser
- cross-checks between the files that have drifted before
"""

from __future__ import annotations

import sys
from pathlib import Path

import pglast
import yaml
from openapi_spec_validator import validate

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"
MIGRATIONS = ROOT / "backend" / "migrations" / "versions"


def _load(name: str) -> dict:
    return yaml.safe_load((SPECS / name).read_text(encoding="utf-8"))


def _resolve(doc: dict, ref: str) -> None:
    node = doc
    for part in ref.removeprefix("#/").split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]


def _refs(node, out: list[str]) -> list[str]:
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str) and v.startswith("#/"):
                out.append(v)
            else:
                _refs(v, out)
    elif isinstance(node, list):
        for v in node:
            _refs(v, out)
    return out


def main() -> int:
    errors: list[str] = []

    openapi = _load("openapi.yaml")
    validate(openapi)
    ops = sum(1 for p in openapi["paths"].values() for m in p if m in {"get", "post", "put", "patch", "delete"})
    print(f"openapi.yaml: valid ({len(openapi['paths'])} paths, {ops} operations)")

    asyncapi = _load("asyncapi.yaml")
    for ref in _refs(asyncapi, []):
        try:
            _resolve(asyncapi, ref)
        except (KeyError, TypeError):
            errors.append(f"asyncapi.yaml: unresolved $ref {ref}")
    print(f"asyncapi.yaml: parsed ({len(asyncapi['channels'])} channels)")

    for sql in [SPECS / "schema.sql", *sorted(MIGRATIONS.glob("*.sql"))]:
        try:
            n = len(pglast.parse_sql(sql.read_text(encoding="utf-8")))
            print(f"{sql.relative_to(ROOT)}: parsed ({n} statements)")
        except pglast.parser.ParseError as exc:
            errors.append(f"{sql.relative_to(ROOT)}: {exc}")

    # Cross-checks: enums that exist in all three specs must match.
    o, a = openapi["components"]["schemas"], asyncapi["components"]["schemas"]
    for name in ("JobStatus", "AgentType", "Signal", "Horizon", "Direction", "RecommendationStatus"):
        if o[name]["enum"] != a[name]["enum"]:
            errors.append(f"enum {name} differs: openapi {o[name]['enum']} vs asyncapi {a[name]['enum']}")
    ws_alert = a["AlertTriggered"]["properties"]["kind"]["enum"]
    if o["AlertKind"]["enum"] != ws_alert:
        errors.append("AlertKind differs between openapi and asyncapi")
    for schema in ("Recommendation", "TradePlan", "AlertTriggered"):
        if "id" not in a[schema]["properties"]:
            errors.append(f"asyncapi {schema} must use `id` for its own id (matches REST)")

    for e in errors:
        print("ERROR:", e, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
