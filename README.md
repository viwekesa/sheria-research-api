# sheria-research-api

FastAPI backend for a Kenyan case-law research assistant used by advocates at law firms. It wraps a research engine as a resumable, multi-tenant HTTP service, so an AI agent can search a firm's corpus of judgments and draft a research note while the **advocate stays in control through three human checkpoints**.

> **Status:** proof of concept, in development. **Built so far:** the research engine in `engine/` as a resumable state machine (slice 1), the FastAPI skeleton (slice 2), **Checkpoints 1, 2 and 3 over HTTP** (slices 3 and 4), then live **SSE run events** and **case search and viewer** over a per-firm corpus (slice 5), and **admin corpus ingest, the compliance audit trail and a tenancy test for every route** (slice 6): Postgres schema and migrations, an append-only audit trail, run creation with redaction and the outbound check, authority sign-off (single and batch) with expiry to deny, the final note with its citation audit, idempotency keys, and in-process advancing of runs with a background sweeper. **Not built yet:** `.docx` export, and a few items that need decisions before a pilot (hosting and region, S3-compatible judgment storage, a worker instead of in-process advancing, search beyond keywords). Sections below marked *(target)* describe the intended setup. See `docs/API_CONTRACT.md` for the current draft of the API.
>
> **Research aid, not legal advice.** Every authority must be verified against the official report, and subsequent history (appeals, overruling, statutory amendment) must be checked by the advocate.

---

## What it does

An advocate submits a research question. The service redacts client identifiers, asks the advocate to confirm what will leave the firm, then lets an AI agent (Claude) search and read judgments from the firm's own corpus. Before any case enters the research note, the quoted passage is verified verbatim against the judgment and the advocate approves it. The final note carries a citation audit.

### The three checkpoints (enforced in code, not by prompt)

| # | Checkpoint | What happens |
|---|---|---|
| 1 | **Outbound check** | The question is scanned for national ID numbers, KRA PINs, phone numbers and emails. The advocate sees the redacted text and must send, edit or cancel. Names are not auto-detected, so the advocate remains the control for those. |
| 2 | **Authority sign-off** | The quoted passage must appear verbatim in the judgment (checked programmatically first). The advocate then approves or denies each authority. Undecided approvals expire to **deny**. |
| 3 | **Citation audit** | Every neutral citation in the final answer is compared with the cases actually opened in that run: `VERIFIED`, `PARTIAL` or `UNVERIFIED` (possible hallucination). |

Other design points: court weight (binding or persuasive under the Constitution's court hierarchy) is computed in code, not guessed by the model; the model can only call three tools (search, read, save authority); every state change is written to an append-only audit trail.

## Architecture

```
React client (kenya-legal-research-web)
        |  HTTPS, JWT (OIDC), SSE for live progress
        v
FastAPI  app/api  ->  app/services  ->  engine/  (research engine, pure Python)
                          |
              Postgres: runs, approvals, audit_events, case metadata, firms, users
              Storage : judgment text (local disk or S3-compatible)
                          |
                    Anthropic API (Claude), behind an injectable client
```

A run is a **persisted state machine**. It advances until a human is needed, saves its state, and resumes when the advocate responds:

```
awaiting_outbound_approval -> running -> awaiting_authority_approval -> running
        |                                                                   |
     cancelled                                   completed | failed | expired
```

## Repository layout

```
sheria-research-api/
├── CLAUDE.md               # standing context for Claude Code
├── README.md
├── pyproject.toml          # uv workspace, ruff and mypy config
├── engine/                 # BUILT: the kenya-case-research package (own pyproject and tests)
│   └── src/kenya_case_research/
│       ├── state.py        # RunState, approvals, statuses (JSON-serialisable)
│       ├── machine.py      # advance / resolve_approvals / expire_overdue / cancel
│       ├── tools.py        # the model's three tools; save_authority returns an approval request
│       ├── ports.py        # ModelClient, AuditSink, StateStore, Clock interfaces
│       ├── checkpoints.py  # Checkpoint 1: redaction
│       ├── audit_report.py # Checkpoint 3: citation audit
│       └── agent.py        # console driver used by the CLI
├── app/
│   ├── main.py
│   ├── api/                # routers: health, me, runs, events, cases, admin, audit
│   ├── core/               # config, auth, logging, errors, request-log middleware
│   ├── db/                 # SQLAlchemy models, tenant-scoped repos, Alembic migrations
│   ├── schemas/            # Pydantic models (generate the OpenAPI contract)
│   ├── services/           # run lifecycle, advancer, audit writer, idempotency
│   └── export_openapi.py
├── alembic.ini, docker-compose.yml, openapi.json
├── scripts/test.sh         # runs the suite against Postgres with no published port
├── tests/                  # app tests (api, services, tenancy, db); engine tests live in engine/tests
└── docs/
    ├── API_CONTRACT.md
    └── ENGINE_DESIGN.md
```

## Getting started

### Working today: the engine

```bash
uv sync
uv run pytest -q                                   # engine tests, offline
uv run ruff check . && uv run ruff format --check .
uv run mypy app engine/src
export ANTHROPIC_API_KEY=...                       # only for real runs, never for tests
uv run kenya-research --corpus ./corpus "Your research question"   # console flow with all 3 checkpoints
```

The CLI reads `CASE_CORPUS_DIR`, `KCR_MODEL`, `KCR_AUDIT_FILE` and `KCR_LOG_LEVEL` (see `engine/.env.example`). Use synthetic or lawfully held judgments only.

### Logging

The engine logs with [structlog](https://www.structlog.org/): key/value events such as `run_started`, `model_step`, `tool_read`, `quote_not_verbatim`, `approval_requested`, `approval_decided`, `run_completed` and `run_failed`. Logs go to **stderr** (so they never mix with prompts), default to `WARNING`, and are switched on with `--log-level INFO|DEBUG` (or `KCR_LOG_LEVEL`). `--json-logs` emits one JSON object per line for production use. The web app will bind `run_id` and `firm_id` once with `structlog.contextvars.bind_contextvars` and they appear on every line.

**Logs never contain the question (raw or redacted), model messages, quoted passages or judgment text.** They carry counts, lengths, citations, ids and statuses. A scrubber blanks well-known sensitive keys as a backstop, and a test runs a full flow with a sentinel question and asserts it appears nowhere in the logs. The audit trail (compliance record) is separate from logs (operations).

```bash
uv run kenya-research --log-level INFO --corpus ./corpus "Your research question"
```

### The HTTP service

```bash
APP_ENV=dev uv run uvicorn app.main:app --reload     # dev: docs at /docs, dev auth stub enabled
curl localhost:8000/api/v1/health
# dev auth stub (APP_ENV=dev only): Authorization: Bearer dev:<role>:<firm-uuid>:<user-uuid>
curl localhost:8000/api/v1/me -H "Authorization: Bearer dev:advocate:$(uuidgen):$(uuidgen)"
```

Outside `APP_ENV=dev` the service refuses to start without `OIDC_ISSUER` and `OIDC_AUDIENCE`, and dev tokens are rejected. `APP_ENV` defaults to `prod`. The principal comes from token claims (`sub`, `name`, `role`, `firm_id`, `firm_name`); the firm and user rows are provisioned on first use, and a user id that is already bound to another firm is refused. The run endpoints need `DATABASE_URL` and (to send a question) `ANTHROPIC_API_KEY`; without them they answer 503 `db.not_configured` / `model.not_configured` rather than guessing.

#### Database and tests

```bash
docker compose up -d db                      # throwaway Postgres 16 (synthetic data only)
export DATABASE_URL=postgresql+psycopg://sheria:sheria@localhost:54329/sheria_test
uv run alembic upgrade head
scripts/test.sh                              # whole suite against that database
```

`scripts/test.sh` runs the tests in a container that shares the database container's network, so **no database port is published**. This matters on Colima, which only tunnels `0.0.0.0` mappings to the host (the compose file maps to `127.0.0.1`, which works on Docker Desktop but is not reachable from the host under Colima). On Docker Desktop you can also run `uv run pytest` directly. If Postgres is unreachable the suite fails loudly instead of skipping, so the tenancy and audit tests cannot be silently skipped.

Run state lives in Postgres, so a restart loses nothing. A background sweeper (every `SWEEP_INTERVAL_SECONDS`, default 30, started with the app) expires overdue questions and approvals to deny and re-advances runs a crashed process left in `running`. The application's database role should be granted only `INSERT` and `SELECT` on `audit_events` (a trigger also rejects `UPDATE`, `DELETE` and `TRUNCATE` for everyone, the owner included).

### Still to come *(target)*

### Prerequisites

- Python 3.12
- [`uv`](https://docs.astral.sh/uv/) (or pip and venv)
- PostgreSQL 15 or later
- An Anthropic API key

### Setup

```bash
git clone <repo-url> sheria-research-api && cd sheria-research-api
uv sync
cp .env.example .env            # then fill in values
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

Interactive API docs are served at `http://localhost:8000/docs` while running.

### Configuration

All configuration is through environment variables. No secrets are committed.

| Variable | Purpose |
|---|---|
| `APP_ENV` | `dev`, `staging` or `prod`. The dev auth stub works only when `dev`. |
| `DATABASE_URL` | Postgres connection string |
| `ANTHROPIC_API_KEY` | Model access |
| `KCR_MODEL` | Model name used by the engine |
| `CORPUS_STORAGE` | *(target)* Where judgment text is stored (local path or S3-compatible bucket) |
| `OIDC_ISSUER`, `OIDC_AUDIENCE` | Token validation |
| `OUTBOUND_TTL_MINUTES` | How long an unconfirmed question waits before the run expires (default 1440) |
| `SWEEP_INTERVAL_SECONDS` | How often the expiry/recovery sweeper runs (default 30; 0 turns it off) |
| `APPROVAL_TTL_MINUTES` | How long a pending authority approval waits before it expires to deny (default 1440) |
| `MAX_UPLOAD_FILES`, `MAX_UPLOAD_BYTES` | Limits for `POST /admin/corpus`: files per request (default 50) and bytes per file (default 5,000,000) |
| `JUDGMENT_STORE_DIR` | Where judgment text is kept (default `./var/judgments`, one folder per firm). Swap for an S3-compatible store once hosting is chosen |
| `SSE_POLL_INTERVAL_SECONDS`, `SSE_MAX_STREAM_SECONDS` | How often a stream checks for new events (default 1) and how long it stays open before the client reconnects (default 900) |
| `OIDC_JWKS_URL` | Optional; defaults to `{OIDC_ISSUER}/.well-known/jwks.json` |
| `CORS_ORIGINS` | Allowed web origins, comma-separated |
| `LOG_LEVEL`, `JSON_LOGS` | Log verbosity (default `INFO`) and JSON lines (default on except in dev) |

### Commands for the app

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy app engine/src
uv run python -m app.export_openapi > openapi.json # contract for the web repo (a test fails if stale)
```

## API overview

**Built:** `GET /health`, `GET /me`, `POST /runs`, `POST /runs/{id}/outbound`, `GET /runs/{id}`, `GET /runs`, `POST /runs/{id}/cancel`, `POST /runs/{id}/authorities/{approval_id}`, `POST /runs/{id}/authorities/batch`, `GET /runs/{id}/note` (JSON), `GET /runs/{id}/events` (SSE), `GET /cases`, `GET /cases/{citation}`, `GET /cases/{citation}/context`, `POST /admin/corpus`, `GET /admin/corpus/stats`, `GET /audit`. Every endpoint in the table is built. Runs are private to the advocate who created them (another user in the same firm gets 404).

Base path `/api/v1`. Bearer JWT. Roles: `advocate`, `admin`, `compliance`. The firm is taken from the token, never from the request body.

| Area | Endpoints |
|---|---|
| Runs | `POST /runs`, `POST /runs/{id}/outbound`, `GET /runs/{id}`, `GET /runs`, `POST /runs/{id}/authorities/{approval_id}`, `POST /runs/{id}/authorities/batch`, `POST /runs/{id}/cancel`, `GET /runs/{id}/note`, `GET /runs/{id}/events` (SSE) |
| Cases (no AI) | `GET /cases`, `GET /cases/{citation}`, `GET /cases/{citation}/context` |
| Admin and compliance | `POST /admin/corpus`, `GET /admin/corpus/stats`, `GET /audit` |
| Meta | `GET /health`, `GET /me` |

Errors use `application/problem+json`. Lists use cursor pagination. Outbound, cancel and authority-decision endpoints accept an `Idempotency-Key`; a repeat returns the original response with an `Idempotent-Replay: true` header. Full shapes are in [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md).

## Corpus and data sourcing

Judgments enter only through the admin ingest endpoint, from files the firm lawfully holds (manual downloads, a licensed KLR subscription, or an NCLR licensing agreement). **Do not scrape Kenya Law.** Its site prohibits automated scraping, bulk extraction and AI training without a licence from the National Council for Law Reporting.

Each judgment must carry a neutral citation such as `[2021] KEHC 123 (KLR)`. Decisions cited only as `[2014] eKLR` are currently skipped at ingest.

## Security and confidentiality

- The raw question is processed in memory only. **Only the redacted, advocate-approved text is stored or sent to the model**, and request bodies for the question endpoints are never logged.
- Every query is scoped by firm. Cross-tenant access is covered by tests.
- Unknown tools, unknown court codes, missing permissions and expired approvals all fail closed.
- The audit table is append-only and records actor, firm, run, event and timestamp.
- The model has no network, shell or file-write tools.
- Tests and fixtures use synthetic data only.

Before using this with real client work, complete a review of advocate-client confidentiality duties and the Data Protection Act, 2019 (registration, cross-border transfer, processing terms with your AI provider, and retention). `docs/ENGINE_DESIGN.md`, section 8, lists the questions to settle. This is a checklist for your advisers, not a compliance conclusion.

## Testing

```bash
uv run pytest -q
```

Tests run offline using a scripted fake model client. **Today** they cover the engine: the run state machine (several tool calls in one turn, approval expiry, crash recovery from a persisted state), redaction, the verbatim-quote gate and the citation audit. **Planned** with the app: idempotent approvals, raw-question-never-stored checks, and cross-tenant isolation on every route.

## Documentation

- [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md): endpoints, types, events, lifecycle
- [`docs/ENGINE_DESIGN.md`](docs/ENGINE_DESIGN.md): engine architecture, 14 design decisions, audit schema, limitations
- [`CLAUDE.md`](CLAUDE.md): rules and conventions for AI-assisted development

## Related repository

[`sheria-research-web`](../sheria-research-web): the React and Material UI client. This repo is the source of truth for the API contract. When it changes, re-export `openapi.json` and regenerate the client there.

## Roadmap

1. ~~Resumable engine and run state machine~~ (done)
2. FastAPI skeleton, auth, problem+json errors, OpenAPI export
3. Checkpoint 1 endpoints, then authority approvals and the final note
4. ~~SSE events, case search and viewer~~ (done)
5. ~~Admin ingest, audit endpoints, tenancy test suite~~ (done)
6. Better retrieval (Postgres full-text or pgvector), `eKLR` citation support, Word export
7. Deployment, retention policy and monitoring

## Contributing

Work in small vertical slices with tests. Follow the rules in `CLAUDE.md`. A change is done when tests, lint and type checks pass, the contract is updated if shapes changed, and audit events exist for any new state change.

## Licence

To be decided before distribution.
