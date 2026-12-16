# Investment Advisory Platform

Multi-agent market analysis that produces recommendations with deterministic trade plans (entry, stop, targets, size).

| Path | What |
|---|---|
| `specs/` | Source of truth: `ARCHITECTURE.md`, `UI_SPEC.md`, `openapi.yaml`, `asyncapi.yaml`, `schema.sql` |
| `IMPLEMENTATION_PLAN.md` | Phases, decisions and progress |
| `backend/` | Python services (FastAPI API now; ingestion, MCP servers, agents and orchestrator later) |
| `infra/` | Local stack (`docker-compose.yml`) |
| `scripts/` | Spec validation and contract code generation |
| `web/` | React app (from Phase 2) |

## Backend: first run

Requires Python 3.12+.

```sh
python -m venv .venv
.venv/Scripts/python -m pip install -e "backend[dev]"   # on macOS/Linux: .venv/bin/python
```

Checks (the same ones CI runs):

```sh
.venv/Scripts/python -m ruff check backend scripts
.venv/Scripts/python scripts/validate_specs.py
.venv/Scripts/python scripts/gen_contracts.py --check
cd backend && ../.venv/Scripts/python -m pytest
```

After changing `specs/openapi.yaml`, regenerate the Pydantic contracts with `python scripts/gen_contracts.py` and commit the result.

## Local stack

Requires Docker.

```sh
docker compose -f infra/docker-compose.yml up -d
curl http://localhost:8080/v1/health
```

`migrate` applies the Alembic migrations before `api` starts. Defaults are dev-only; copy `infra/.env.example` to `infra/.env` to change them.

## Schema changes

Add a new Alembic migration under `backend/migrations/versions/` and mirror the change in `specs/schema.sql`. Never edit an applied migration.
