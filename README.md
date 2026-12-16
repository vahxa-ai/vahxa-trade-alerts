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

### Signing in

Every endpoint except `/v1/health` needs an OIDC access token, and each operation's minimum role is
`x-required-role` in `specs/openapi.yaml` (viewer < analyst < admin). Locally, Keycloak imports the
`advisor` realm from `infra/keycloak/` with one dev-only user per role (`viewer`/`viewer-dev`,
`analyst`/`analyst-dev`, `admin`/`admin-dev`). To get a token from the command line:

```sh
TOKEN=$(curl -s http://localhost:8081/realms/advisor/protocol/openid-connect/token \
  -d grant_type=password -d client_id=advisor-dev-cli -d username=analyst -d password=analyst-dev \
  | python -c "import json,sys; print(json.load(sys.stdin)['access_token'])")
curl -H "Authorization: Bearer $TOKEN" http://localhost:8080/v1/me
```

Without `ADVISOR_AUTH_ISSUER` and `ADVISOR_AUTH_AUDIENCE` the API answers 503 on protected
endpoints; there is no setting that turns authentication off. The local stack, including the
Keycloak realm import, has not been run yet.

## Schema changes

Add a new Alembic migration under `backend/migrations/versions/` and mirror the change in `specs/schema.sql`. Never edit an applied migration.
