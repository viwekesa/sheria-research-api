# kenya-legal-research-api

FastAPI backend for a Kenyan case-law research assistant used by advocates at law firms. It wraps the research engine in `engine/` (the `kenya-case-research` package) as a resumable, multi-tenant HTTP service. A separate React client (`kenya-legal-research-web`) consumes it.

Read first: @docs/ENGINE_DESIGN.md (engine design and decisions) and @docs/API_CONTRACT.md (endpoints and shapes).

## Non-negotiable rules

These protect advocate-client confidentiality and the integrity of legal research. Do not weaken them to make something easier.

1. **Human checkpoints are enforced in code, never by prompt alone.** Three checkpoints: (1) outbound check: the advocate confirms the redacted question before anything goes to the model; (2) authority sign-off: a quote must be verified verbatim against the judgment, then the advocate approves; (3) citation audit on the final answer.
2. **Never persist or log the raw question text.** The raw text is processed in memory to produce the redacted preview and is then discarded. Only the redacted, advocate-approved text is stored or sent to the model. Do not log request bodies for `POST /runs` or `/outbound` (check middleware, APM and error reporters).
3. **No scraping of Kenya Law or any site.** Judgments enter only through the admin ingest endpoint from files the firm lawfully holds. The service makes no outbound fetches of judgments.
4. **Fail closed.** Unknown tool, unknown court code, expired approval, missing permission: deny. Pending approvals expire to **deny**.
5. **Tenancy.** Every query is scoped by `firm_id` taken from the authenticated principal, never from the request body. Every endpoint that touches runs, cases, corpus or audit needs a cross-tenant test.
6. **Audit every state change** with actor, firm, run, event type and timestamp. The audit table is append-only (no UPDATE/DELETE from app code).
7. **Synthetic data only** in tests, fixtures, docs and seeds. No real client data and no real judgments in the repo.
8. **The model can only call the three engine tools** (search, read, save authority). Do not add network, shell or file-write tools for the model.

## Architecture

```
FastAPI (app/api) -> services (app/services) -> engine (engine/src/kenya_case_research)
                         |                          |
                    Postgres (runs, approvals, audit, cases metadata)
                    Object storage / local dir (judgment text)
```

- `engine/`: the research engine. Pure Python, no web or DB code. Keep it that way; extend it through interfaces (`CaseSource`, an audit sink, a state store).
- `app/api/`: routers only (validation, auth dependency, response models). No business logic.
- `app/services/`: run orchestration, approvals, corpus ingest, exports.
- `app/db/`: SQLAlchemy 2.x models, Alembic migrations.
- `app/schemas/`: Pydantic v2 request and response models. These generate the OpenAPI contract.
- `app/core/`: config, auth, logging, errors.

## Run state machine (the central design)

The engine currently blocks on `input()`. In the service, a run is a **persisted state machine**: advance until a human is needed, save state, return; resume when the human responds.

Statuses: `awaiting_outbound_approval`, `running`, `awaiting_authority_approval`, `completed`, `cancelled`, `failed`, `expired`.

Rules:
- Persist after every step: `messages`, opened cases, saved authorities, pending approvals, turn count. A crash must be recoverable by re-advancing from the last persisted state.
- The model may emit **several `tool_use` blocks in one turn** (including several `save_authority`). Collect all pending approvals, and resume only when all are decided; then return all `tool_result` blocks together in one user message.
- Advancing a run is idempotent. Approval endpoints accept an `Idempotency-Key` and ignore repeats.
- Approvals have `expires_at`; a sweeper marks overdue ones denied and the run continues or ends accordingly.
- Loop control stays `stop_reason`-based (`tool_use` continues, `end_turn` finishes). `max_turns` is only a backstop.
- The engine's verbatim-quote check runs **before** any human approval is requested.

## Conventions

- Python 3.12. Type hints everywhere; `mypy --strict` on `app/` and `engine/`.
- FastAPI + Pydantic v2; SQLAlchemy 2.x; Alembic; Postgres. Ask before adding other major dependencies.
- Errors use RFC 7807 `application/problem+json` with a stable `type` code.
- Lists are cursor-paginated. All IDs are UUIDs. Timestamps are UTC ISO-8601.
- Auth: OIDC bearer JWT; roles `advocate`, `admin`, `compliance`. Provide a clearly-marked dev auth stub that is disabled unless `APP_ENV=dev`.
- The Anthropic client is created once, behind an interface, and injected. Tests use a scripted fake client. **Tests never touch the network.**
- Configuration via environment variables (pydantic-settings). No secrets in the repo.
- Keep functions small; no business logic in routers; no raw SQL outside `app/db/`.

## Commands (target; create them if missing)

```bash
uv sync                                  # install
uv run uvicorn app.main:app --reload     # run dev server
uv run pytest -q                         # tests (engine + app)
uv run ruff check . && uv run ruff format --check .
uv run mypy app engine/src
uv run alembic upgrade head              # migrate
uv run python -m app.export_openapi > openapi.json   # contract for the web repo
```

## Definition of done

A change is done when: tests added and passing (including a cross-tenant test where relevant); lint and mypy clean; `openapi.json` re-exported if the API changed; `docs/API_CONTRACT.md` updated if shapes changed; audit events emitted for new state changes; no raw question text in logs.

## Open decisions: propose options and ask before choosing

- Job runner for advancing runs (in-process background task with DB-persisted state for MVP vs a worker such as arq or Celery).
- Search backend (keyword now; Postgres full-text or pgvector next).
- Judgment text storage (local disk vs S3-compatible).
- Hosting and region (depends on the firm's Data Protection Act review).
