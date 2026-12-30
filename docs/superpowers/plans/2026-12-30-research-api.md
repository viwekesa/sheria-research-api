# Kenya Legal Research API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose the `kenya_case_research` engine as a multi-tenant FastAPI service where every run is a persisted, resumable state machine with the three human checkpoints enforced in code.

**Architecture:** The engine becomes a pure, synchronous `advance(state, deps) -> state` step function over a serialisable `RunState`; it never blocks and never prints. `app/services` loads state from Postgres, calls `advance`, and saves it. Routers are thin. The CLI keeps working as a console adapter that drives the same core with `input()`.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.x (sync) + psycopg 3, Alembic, Postgres, pytest, ruff, mypy --strict. Dependencies need sign-off first (see "Dependencies to approve").

**Spec:** `CLAUDE.md`, `docs/ENGINE_DESIGN.md`, `docs/API_CONTRACT.md`.

## Source facts that shape the plan

- `engine/` is **not in this repo**. The only copy found is `~/Downloads/SALIRA/kenya-case-research` (735 lines, 5 test files, 3 synthetic fixtures). Slice 0 copies it in unchanged and proves the existing tests pass before anything is refactored.
- Blocking points today: `sanitize_query()` (Checkpoint 1, `input_fn`), `ResearchSession._save_authority()` (Checkpoint 2, `print` + `input_fn`), and `agent.run()` (messages and `opened`/`saved` live in locals and instance attributes).
- `response.content` holds SDK objects, which are not JSON-serialisable. State must store plain dicts.
- `audit()` writes JSONL to a global path; `citation_audit()` returns prose, not structured data.

## Global Constraints

- Python 3.12; type hints everywhere; `mypy --strict` on `app/` and `engine/src`.
- RFC 7807 `application/problem+json` errors with stable `type` codes; cursor pagination; UUID ids; UTC ISO-8601.
- `firm_id` only from the authenticated principal. Cross-firm access returns **404**, not 403.
- Raw question text is never persisted or logged. Only redacted, advocate-approved text is stored or sent to the model.
- Fail closed: unknown tool, unknown court code, expired approval, missing permission all deny.
- Audit table is append-only (DB-enforced). Every state change emits an audit event.
- Synthetic data only. Tests never touch the network (a localhost Postgres is allowed).
- The model has exactly three tools: `search_cases`, `read_case`, `save_authority`.

## Review Focus

- **Raw text echoed by framework errors:** FastAPI 422 bodies include `input`; must be stripped on `POST /runs` and `/outbound`.
- **`read_case` and `save_authority` for the same case in one turn:** today sequential execution lets the save pass. Planned: reject, because the model had not yet seen the text. This is stricter than the current engine and needs your sign-off.
- **Late decisions:** approving after the run is cancelled, expired or completed returns 409 and changes nothing.
- **Double advance:** two workers (or a repeated request) must produce exactly one model call per step.
- **Phones with spaces or hyphens** (`0712 345 678`) are not matched by the current regex. Pin current behaviour as a known limitation and surface `redactions` counts so the advocate sees what was caught.

---

## File structure

```
engine/                                  # copied from ~/Downloads/SALIRA/kenya-case-research
  src/kenya_case_research/
    state.py        NEW  RunState, ApprovalRequest, ApprovalDecision, enums (JSON round-trip)
    ports.py        NEW  ModelClient, StateStore, AuditSink, Clock Protocols; ModelResponse
    tools.py        NEW  ToolExecutor: search/read/save_authority -> ToolOutcome (no I/O, no input)
    machine.py      NEW  start(), advance(), resolve_approvals(), expire_overdue(), cancel()
    audit_report.py NEW  structured citation audit + text renderer
    checkpoints.py  MOD  redact() returns [Redaction]; sanitize_query() stays as CLI helper
    session.py      MOD  thin console facade over ToolExecutor (keeps old tests meaningful)
    agent.py        MOD  run() = console driver over machine.advance
    audit.py        MOD  JsonlAuditSink implementing AuditSink
app/
  main.py, export_openapi.py
  core/    config.py auth.py errors.py logging.py clock.py
  db/      base.py models.py session.py migrations/ (alembic)
  schemas/ runs.py cases.py admin.py audit.py common.py
  services/ runs.py approvals.py advancer.py sweeper.py corpus.py events.py exports.py idempotency.py
  api/     deps.py health.py me.py runs.py cases.py admin.py audit.py events.py
tests/     conftest.py (fake client, clock, db, tokens), api/, services/, tenancy/
```

---

## 1. Engine refactor

### Interfaces (engine/src/kenya_case_research)

```python
# state.py
class RunStatus(StrEnum): AWAITING_OUTBOUND_APPROVAL, RUNNING, AWAITING_AUTHORITY_APPROVAL,
                          COMPLETED, CANCELLED, FAILED, EXPIRED
class Decision(StrEnum): APPROVE, DENY, EXPIRED

@dataclass(frozen=True)
class ApprovalRequest:           # created only AFTER the verbatim check passes
    id: str; tool_use_id: str; citation: str; case_key: str
    proposition: str; quoted_passage: str; relevance: str; expires_at: datetime
@dataclass(frozen=True)
class ApprovalDecision:
    approval_id: str; decision: Decision; note: str = ""; decided_by: str | None = None

@dataclass
class RunState:                  # everything needed to resume; JSON-serialisable
    status: RunStatus
    redacted_question: str       # the only form of the question that exists here
    messages: list[dict[str, Any]]            # plain dicts, never SDK objects
    opened: dict[str, int]                    # case_key -> turn in which it was opened
    saved: list[SavedAuthority]
    pending: list[ApprovalRequest]
    decisions: dict[str, ApprovalDecision]    # approval_id -> decision
    turn_results: dict[str, dict[str, Any]]   # tool_use_id -> tool_result for current turn
    turn: int; final_text: str | None; failure_reason: str | None
    def to_json(self) -> dict[str, Any]; @classmethod from_json(cls, d) -> RunState

# ports.py
@dataclass(frozen=True)
class ModelResponse: stop_reason: str; content: list[dict[str, Any]]
class ModelClient(Protocol):  def create(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelResponse
class StateStore(Protocol):   def load(self, run_id: UUID) -> RunState; def save(self, run_id: UUID, state: RunState, expected_version: int) -> int
class AuditSink(Protocol):    def emit(self, event: AuditEvent) -> None
class Clock(Protocol):        def now(self) -> datetime

# machine.py  (all pure with respect to I/O except via ports)
def start(redacted_question: str) -> RunState                       # status RUNNING, messages=[user question]
def advance(state, *, client, source, audit, clock, cfg) -> RunState  # runs until human needed or terminal
def resolve_approvals(state, decisions, *, audit, clock) -> RunState
def expire_overdue(state, *, audit, clock) -> RunState             # overdue -> Decision.EXPIRED (treated as deny)
def cancel(state, *, audit, clock) -> RunState
```

### Mapping from existing code

| Today | Becomes |
|---|---|
| `sanitize_query` loop | Service layer: `redact()` on create/edit; send/edit/cancel are API calls. `sanitize_query` stays for the CLI only. |
| `ResearchSession.handle` | `ToolExecutor.execute(block, state) -> ToolOutcome`, where `ToolOutcome` is `Result(tool_result)` or `NeedsApproval(ApprovalRequest, ...)`. |
| `_save_authority` | Same gates in same order (read-before-cite, length, verbatim), then returns `NeedsApproval` instead of printing and calling `input`. |
| `agent.run` loop | `advance()`. `stop_reason` drives it; `max_turns` is a backstop that sets `FAILED`. |
| `session.opened/saved` | `state.opened`, `state.saved`. |
| `citation_audit` | `audit_report.citation_audit(state) -> list[CitationAuditRow]` plus `render_text()` for the CLI. |
| `audit()` global JSONL | `AuditSink`; `JsonlAuditSink` for CLI, `DbAuditSink` in the app. |

### `advance` rules

1. Invariant: if the last message is an assistant message containing `tool_use` blocks, those tools are unanswered. Re-advancing executes them. This is what makes crash recovery work. `search`/`read` are deterministic, so re-execution is safe.
2. Execute **all** `tool_use` blocks of the turn. Immediate results go into `turn_results`. Each `save_authority` that passes the verbatim check adds an `ApprovalRequest` to `pending`.
3. If `pending` is non-empty, set `AWAITING_AUTHORITY_APPROVAL`, return. The caller persists.
4. When every pending request has a decision (approve, deny or expired), build **one** user message with every `tool_result` in the original `tool_use` order, clear `pending`/`turn_results`, set `RUNNING`, continue.
5. `end_turn` sets `COMPLETED` and stores `final_text`. Any other `stop_reason` sets `FAILED` with the reason. `turn >= max_turns` sets `FAILED`.
6. Read-before-cite uses `opened[case_key] < current turn`, so a case opened in the same turn does not count (see Review Focus).
7. Messages are stored via `ModelResponse.content` dicts (`block.model_dump()` in the real adapter) so thinking blocks round-trip unchanged.

### Test migration

- **Slice 0 (before refactor):** copy engine and run the existing 5 test files green. These become characterisation tests.
- `test_citations_courts.py`, `test_corpus.py`: unchanged.
- `test_checkpoints.py`: unchanged for `sanitize_query`; add tests for structured `redact()` counts.
- `test_session.py`: keep through the console facade (`ResearchSession.handle` delegating to `ToolExecutor` with a synchronous approver). Add one test per outcome type on `ToolExecutor` directly.
- `test_agent.py`: `FakeClient` and `response()` in conftest change to emit `ModelResponse`; assertions are unchanged (VERIFIED/UNVERIFIED, cancel, `max_tokens`, backstop). The only intentional behaviour change is rule 6, covered by a new test.

---

## 2. Database schema

All tables have `id uuid pk`, `created_at timestamptz`. Every tenant table carries `firm_id` and every query filters on it.

| Table | Columns (beyond id) | Notes |
|---|---|---|
| `firms` | name | |
| `users` | firm_id, oidc_sub (unique), name, role (`advocate`/`admin`/`compliance`) | Provisioned on first valid JWT or by admin; role from token claim |
| `runs` | firm_id, created_by, status, matter_ref, redacted_question, redactions jsonb, state jsonb, version int, expires_at, failure_reason, note jsonb, locked_by, lease_until, updated_at | `state` is `RunState.to_json()`. `version` is the optimistic lock. Lease columns stop two workers advancing one run. Index `(firm_id, status, created_at desc, id)` for the cursor list. |
| `approvals` | firm_id, run_id, tool_use_id, case_key, citation, proposition, quoted_passage, relevance, status (`pending`/`approved`/`denied`/`expired`), decided_by, decided_at, note, expires_at | Unique `(run_id, tool_use_id)`. Partial index on `status='pending'` by `expires_at` for the sweeper. |
| `idempotency_keys` | firm_id, key, route, request_hash, response_status, response_body jsonb | Unique `(firm_id, route, key)`. Same key with a different hash returns 422 `idempotency.key_reuse`. Response bodies contain only redacted data. |
| `run_events` | firm_id, run_id, seq bigserial, event, payload jsonb | SSE replay source; `seq` is `Last-Event-ID`. Separate from audit because progress messages are not state changes. |
| `audit_events` | firm_id, run_id null, actor_id null, actor_type (`user`/`system`/`model`), event, detail jsonb, ts | Append-only: `BEFORE UPDATE OR DELETE` trigger raises, and the app DB role has `INSERT, SELECT` only. |
| `cases` | firm_id, case_key, citation, title, court_code, year, storage_uri, text_sha256, char_count, ingested_by | Unique `(firm_id, case_key)`. Text lives behind a `JudgmentStore`, not in this table. |

Audit `detail` never contains question text or the judgment body. Allowed: redacted query, citations, counts, notes.

### Migration plan (Alembic, one revision per slice that needs it)

- `0001_firms_users` (Slice 2/3)
- `0002_runs_approvals_idempotency_events` (Slice 3; `approvals` columns used from Slice 4)
- `0003_audit_events_immutable` (Slice 3, because Checkpoint 1 needs audit): table, trigger, role grants
- `0004_cases` (Slice 5)

CI runs `alembic upgrade head` on an empty database, then `alembic check` for drift against the models, then downgrade/upgrade once. App role and migration role are separate.

---

## 3. Endpoints in vertical slices

| Slice | Endpoints | Notes |
|---|---|---|
| 0 | none | Copy engine in, root `pyproject`, uv workspace, ruff/mypy config, existing tests green |
| 1 | none | Engine state machine and tests (no web, no DB) |
| 2 | `GET /health`, `GET /me` | Config, JWT auth plus dev stub (only when `APP_ENV=dev`), problem+json, OpenAPI export, request logging that never logs bodies |
| 3 | `POST /runs`, `POST /runs/{id}/outbound`, `GET /runs/{id}`, `GET /runs`, `POST /runs/{id}/cancel` | Checkpoint 1; migrations 0001-0003; DB audit sink; advancer starts on `send` |
| 4 | `POST /runs/{id}/authorities/{approval_id}`, `POST /runs/{id}/authorities/batch`, `GET /runs/{id}/note?format=json` | Checkpoints 2 and 3; idempotency; sweeper. Declare `/batch` before `/{approval_id}` or type the id as UUID so routes cannot collide. |
| 5 | `GET /runs/{id}/events` (SSE), `GET /cases`, `GET /cases/{citation}`, `GET /cases/{citation}/context` | Migration 0004. The `/cases` endpoints use a per-firm `DbCorpus` implementing `CaseSource`, which the engine also uses, so there is one search path. |
| 6 | `POST /admin/corpus`, `GET /admin/corpus/stats`, `GET /audit` | Role checks; the tenancy matrix completed |
| after 6 | `GET /runs/{id}/note?format=docx` | Needs a docx dependency, which I'll ask about when we get there |

### Behaviour decisions inside the slices (please confirm or change)

- Approval TTL and outbound TTL are configurable, default 24h each.
- Expired **authority** approvals count as denied and the run **continues** (the model is told not to rely on them). An expired **outbound** approval ends the run as `expired`.
- Cancel marks pending approvals denied, audits each, and sets `cancelled`.
- Approving or denying after the run is terminal returns 409 `approval.not_pending`.

---

## 4. Testing strategy

All tests run offline. Postgres is a local service (`TEST_DATABASE_URL`); a conftest guard patches `socket.connect` to raise for any non-loopback address.

| Concern | Test |
|---|---|
| Scripted client | `ScriptedClient(turns)` returns `ModelResponse`s in order and records every `create()` call's `messages` so tests can assert what was sent. Raises if the script is exhausted. |
| Multi `tool_use` per turn | Turn emits `read_case` + 2 x `save_authority` + `search_cases`. Assert: status `awaiting_authority_approval` with 2 pending; deciding one leaves it waiting and makes no model call; deciding the second makes exactly one more call whose last user message contains 4 `tool_result`s in the original order. Variants: approve+deny, deny+expire, all denied. |
| Verbatim gate | Fabricated quote returns an error result with no approval row and no pending state, in the same turn as a valid save (the valid one still gets its approval). |
| Expiry | Injected `FakeClock`. Advance past `expires_at`, run `sweeper.run_once()`: approvals `expired`, audit emitted, run continues to completion. Outbound expiry yields `expired`. A decision submitted after expiry gets 409. |
| Idempotency | Same key twice yields identical response, one audit event, one model call. Same key with a different body gives 422. Same key from another firm is independent. Concurrent duplicates (threads) yield one effect. |
| Crash recovery | Persist after the assistant message, discard the in-memory state, rebuild from the store, `advance` again: the tool results are produced and no model call repeats. Also recover mid-turn with partial `turn_results`. |
| Concurrency | Two `advance` attempts on one run: the second loses the lease or the version check and does nothing. |
| Raw text never stored or logged | Sentinel question containing a unique token, a KRA PIN and a phone. After create, edit, send and failure paths: scan every text/jsonb column of every table, `caplog`, captured stdout/stderr, 422 and 500 response bodies, the SSE stream, the audit table, and the `ScriptedClient` call log. The token appears nowhere; the redacted form appears. Also test an Sentry-style `before_send` scrubber if an error reporter is added. |
| Cross-tenant | Firm A creates a run, approval, case, audit event. Firm B's token against each route returns 404 (lists return empty). A generated test walks `app.routes` and fails if any route is neither in the tenancy matrix nor in an explicit `PUBLIC` set (`/health`), so new routes fail closed. Also assert `firm_id` in a request body is ignored, and a `ScriptedClient`-driven run never reads another firm's cases. |
| Roles | admin-only, compliance-only routes return 403 for other roles; missing or invalid JWT returns 401; dev stub returns 404/refuses unless `APP_ENV=dev`. |
| Audit append-only | As the app role, `UPDATE` and `DELETE` on `audit_events` raise. Each state change in the contract has an audit-event assertion. |
| Contract | `export_openapi` output is deterministic; a test compares against the committed `openapi.json`. |

---

## 5. Open decisions

### Job runner: recommend in-process background task with DB lease
- **MVP choice:** `advance_run(run_id)` is a single idempotent entry point. A FastAPI `BackgroundTasks` call (running in the threadpool) triggers it after `send` and after the final approval. On startup and every 30s a sweeper re-advances `running` runs whose lease expired.
- **Why:** zero new infrastructure, and persisted state plus the lease make a crash harmless.
- **Cost:** model calls share the web process; a deploy mid-call wastes that call; several uvicorn workers rely on the lease being right.
- **Upgrade path:** arq/Celery later only needs to call the same `advance_run`. Choose a worker when runs exceed a minute or two routinely or you need more than one API replica.

### Search backend: recommend keep keyword behind `CaseSource` now, Postgres full-text next
- Keyword scoring is explainable and already tested; building `DbCorpus` loads the firm's judgments through `JudgmentStore` with an in-process cache invalidated on ingest. This is fine for hundreds of judgments.
- Move to a `tsvector` column plus GIN index once the corpus is a few thousand documents or conceptual recall complaints appear. pgvector comes after that and needs a dependency and an embedding provider decision (another data flow to review).

### Judgment text storage: recommend a `JudgmentStore` interface, local disk for dev
- `cases` stores metadata and `storage_uri`; text sits behind the interface. Local disk is simplest but lost on ephemeral hosting and not shareable across replicas. S3-compatible (S3, MinIO, R2) is the production answer; pick it once hosting is chosen. Encryption at rest and per-firm key prefixes come with it.

### Hosting and region: decide before any pilot
- This depends on the firm's Data Protection Act review (cross-border transfer, the AI provider's processing and retention terms, client engagement letters). I'm not able to settle that; counsel should. Nothing in the plan blocks on it: storage, DB and config are all environment-driven and region-agnostic. Until then, run only with synthetic data.

---

## Dependencies to approve (per CLAUDE.md, ask before adding)

Runtime: `fastapi`, `uvicorn`, `pydantic-settings`, `sqlalchemy`, `alembic`, `psycopg[binary]` (v3), `pyjwt[crypto]` (OIDC JWT validation; JWKS fetch behind an interface, injected in tests), `python-multipart` (corpus upload), `anthropic` (already an engine dependency).
Dev: `pytest`, `httpx` (TestClient), `ruff`, `mypy`.
Deliberately **not** adding: an SSE library (hand-rolled `StreamingResponse`), `pytest-socket` (small conftest guard), testcontainers (use docker-compose Postgres), `python-docx` (deferred).

---

## Slice 0: Bring the engine in

**Files:** Create `engine/` (copy), `pyproject.toml` (uv workspace, Python 3.12, ruff, mypy), `docker-compose.yml` (Postgres for tests).
**Produces:** a green baseline.

- [ ] Copy `src/`, `tests/`, `pyproject.toml` from `~/Downloads/SALIRA/kenya-case-research` into `engine/`; do not copy its `docs/DESIGN.md` (duplicates `docs/ENGINE_DESIGN.md`) or `.DS_Store`.
- [ ] Run `uv sync && uv run pytest -q engine` and expect all existing tests pass unchanged.
- [ ] Add `.gitignore` entries (`.idea/`, `.venv/`, `*.jsonl`, `.env`).
- [ ] Commit `chore: import engine baseline`.

## Slice 1: Resumable state machine (engine only)

**Files:** Create `state.py`, `ports.py`, `tools.py`, `machine.py`, `audit_report.py`, `tests/test_machine.py`, `tests/test_state_roundtrip.py`. Modify `checkpoints.py`, `session.py`, `agent.py`, `audit.py`, `conftest.py`.

- [ ] Write failing tests, one named test per row: `test_state_json_roundtrip`, `test_multi_tool_use_waits_for_all_decisions`, `test_results_returned_in_original_order_in_one_message`, `test_fabricated_quote_creates_no_approval`, `test_read_and_save_same_turn_rejected`, `test_expired_approval_treated_as_deny`, `test_recover_from_assistant_message_with_unanswered_tools`, `test_end_turn_completes`, `test_unexpected_stop_reason_fails`, `test_max_turns_backstop_fails`, `test_cancel_denies_pending`, `test_redact_returns_structured_counts`, `test_audit_events_emitted_per_transition`.
- [ ] Run them and see them fail.
- [ ] Implement the interfaces in section 1 (`state.py`, `ports.py`, `tools.py`, `machine.py`, `audit_report.py`).
- [ ] Rebuild `agent.run` and `ResearchSession` as console adapters; migrate `conftest.py` helpers to `ModelResponse`.
- [ ] Run `uv run pytest -q engine`, `ruff`, `mypy engine/src` and expect all clean.
- [ ] Commit `feat(engine): resumable run state machine`.
- [ ] **Stop for review.**

## Slice 2: App skeleton

**Files:** Create `app/main.py`, `app/core/{config,auth,errors,logging,clock}.py`, `app/api/{deps,health,me}.py`, `app/export_openapi.py`, `tests/api/test_health.py`, `tests/api/test_errors.py`, `tests/api/test_auth.py`.

- [ ] Tests: `test_health_no_auth`, `test_problem_json_shape_and_stable_type`, `test_validation_error_does_not_echo_input`, `test_missing_bearer_is_401`, `test_dev_stub_refused_outside_dev`, `test_role_dependency_fails_closed`, `test_request_logging_omits_bodies`, `test_openapi_export_deterministic`.
- [ ] Implement `Settings(BaseSettings)` (env only), `Principal(user_id, firm_id, role)`, `require_role(*roles)`, `JwtVerifier` Protocol (injected), `DevAuthStub` (only if `APP_ENV=dev`), problem+json handlers (including a `RequestValidationError` handler that drops `input`), `GET /health`, `GET /me`.
- [ ] Run `pytest`, `ruff`, `mypy app engine/src`; export `openapi.json`; commit; **stop for review.**

## Slice 3: Checkpoint 1

**Files:** Create migrations 0001-0003, `app/db/*`, `app/schemas/runs.py`, `app/services/{runs,advancer,idempotency}.py`, `app/api/runs.py`, `tests/api/test_runs_outbound.py`, `tests/tenancy/test_runs_tenancy.py`, `tests/api/test_no_raw_question.py`.

- [ ] Tests first (names): `test_create_run_returns_redacted_only`, `test_edit_re_redacts_and_stays_awaiting`, `test_send_moves_to_running_and_calls_model_with_redacted_text`, `test_cancel_before_send_never_calls_model`, `test_raw_question_absent_everywhere` (sentinel scan from section 4), `test_list_runs_cursor_pagination_and_filters`, `test_cross_tenant_runs_404`, `test_each_transition_writes_audit_event`, `test_audit_update_delete_rejected_for_app_role`.
- [ ] Implement per section 2 and the endpoints; `send` calls `advancer.schedule(run_id)`.
- [ ] Run everything; export OpenAPI; update `docs/API_CONTRACT.md` if shapes moved; commit; **stop for review.**

## Slice 4: Checkpoints 2 and 3

**Files:** Create `app/services/{approvals,sweeper}.py`, `app/api/runs.py` additions, `tests/services/test_multi_tool_use.py`, `test_expiry.py`, `test_idempotency.py`, `tests/tenancy/test_approvals_tenancy.py`.

- [ ] Tests: everything under "Multi tool_use", "Expiry", "Idempotency", "Crash recovery", "Concurrency", plus `test_note_contains_citation_audit_rows` and `test_late_decision_409`.
- [ ] Implement approval decision, batch, sweeper (`run_once(clock)`), note assembly (`ResearchNote` from `RunState` + `audit_report`).
- [ ] Verify, export OpenAPI, commit, **stop for review.**

## Slice 5: SSE and cases

**Files:** Create migration 0004, `app/services/{events,corpus}.py`, `app/api/{events,cases}.py`, `JudgmentStore` + `LocalJudgmentStore`, `DbCorpus`.

- [ ] Tests: `test_sse_replays_from_last_event_id`, `test_sse_only_own_firm`, `test_case_search_scoped_to_firm`, `test_case_context_returns_before_match_after`, `test_unknown_citation_404`, `test_engine_and_cases_endpoint_use_same_source`.
- [ ] Implement; verify; commit; **stop for review.**

## Slice 6: Admin, audit, tenancy sweep

- [ ] Tests: `test_corpus_upload_reports_ingested_skipped_duplicate`, `test_corpus_admin_only`, `test_audit_compliance_only_and_filterable`, `test_every_route_in_tenancy_matrix_or_public`.
- [ ] Implement `POST /admin/corpus`, `GET /admin/corpus/stats`, `GET /audit`; ingest rejects non-`.txt`, bounds size, never makes an outbound fetch.
- [ ] Verify; update contract docs; commit; **stop for review.**

---

## Self-review

- Spec coverage: five requested items mapped to sections 1-5; all contract endpoints placed (docx after Slice 6); all eight non-negotiable rules have a named test.
- Types: `RunState`, `ApprovalRequest`, `ApprovalDecision`, `ModelResponse`, `StateStore.save(expected_version)` are used with the same names in Slices 1, 3 and 4.
- Gaps flagged rather than assumed: engine missing from repo, rule 6 behaviour change, expiry semantics, dependency list.


---

## Deviations recorded during implementation

- **Slice 3 migrations:** `0002` holds `runs` and `idempotency_keys`; `approvals` and `run_events` move to the slices that use them (Slices 4 and 5). Audit is `0003`.
- **Run visibility:** runs are private to their creator (not firm-wide), and only `advocate` may use the run endpoints. Least privilege; relax deliberately if the firm wants shared runs.
- **Test runner:** `scripts/test.sh` runs the suite inside a container on the database container's network, so no database port is published. Colima does not tunnel loopback-only mappings, and publishing on all interfaces was rejected.
- **Provisioning:** firms and users are created on first sight from token claims and committed immediately (a user id bound to another firm is refused); a test caught that this must not depend on a later write.
- **Slice 4, no `approvals` table:** pending approvals and their decisions live in `runs.state` (the engine's source of truth); `runs.expires_at` holds the earliest open deadline and migration `0004` adds a partial index on it for the sweeper. A second copy of approval state would only be able to drift, and every decision is already in `audit_events` with actor and note.
- **Slice 4, sweeper:** one `Sweeper.run_once` expires overdue outbound questions and authority approvals and re-advances stranded runs. It runs at startup and every `SWEEP_INTERVAL_SECONDS` inside the app. The earlier `recover_on_startup` setting is replaced by it.
- **Slice 4, lease:** the advancer's final state save now releases the lease when a run starts waiting for a human, so a prompt approval can re-claim the run immediately. A mutation test showed the first version of the test could not see this, because a later `release` hid it.
- **`format=docx`:** still deferred (needs a docx dependency, which will be asked about first).
- **Slice 5, migration number:** `run_events` and `cases` are migration `0005` (`0004` became the expiry index in Slice 4).
- **Slice 5, one search implementation:** the engine's keyword search moved into `InMemoryCorpus`; the folder `LocalCorpus` and the service's per-firm `CorpusCatalog` both build on it, so the model and `/cases` search identically. The catalog caches a firm's corpus and rebuilds it when the firm's `(count, max id)` fingerprint changes.
- **Slice 5, two tenancy layers:** `CaseRepo` filters by firm, and `LocalJudgmentStore.get` refuses a storage uri that belongs to another firm. A mutation check showed each layer masks the other, so the repo has its own direct test.
- **Slice 5, browse vs search:** without `query`, `GET /cases` lists from the database (keyset cursor on year and key); with `query` it uses the shared search (offset cursor, capped at 1000). The two cursor kinds are not interchangeable.
- **Slice 5, SSE:** polls `run_events` (default every second) instead of using Postgres LISTEN/NOTIFY, holds no database connection while idle, and ends after `SSE_MAX_STREAM_SECONDS`. Auth stays a bearer header, so the web client needs a fetch-based SSE reader. The cancel path emits `approval.resolved` for the approvals it denies.
- **Judgment storage:** local disk behind `JudgmentStore`, as recommended. Case-insensitive quote context lives in the engine (`quotes.locate_quote`) and reuses the verbatim check's normalisation.
- **Slice 6, content-addressed judgment store:** `JudgmentStore.put(firm_id, text)` names the file after a hash of the text (it was a hash of the case key). Repeated or racing uploads of one judgment are then harmless and a different text can never overwrite an existing file. A duplicate citation keeps the original text.
- **Slice 6, ingest results:** the contract listed three per-file statuses; a fourth, `rejected` (with a reason code), covers files that are not usable text or are too large. Each file runs in its own savepoint, so a duplicate race or a storage error affects that file only.
- **Slice 6, skipped files live in the audit trail** (`case_skipped`) rather than a new table; `GET /admin/corpus/stats` reads the last 50. Ingested files are audited as `case_ingested`.
- **Slice 6, route matrix:** FastAPI 0.170 wraps included routers, so `app.routes` no longer lists endpoints. The matrix reads routes from the OpenAPI schema, and a second test fails if any route is hidden from it (`include_in_schema=False`). A route with no cross-tenant probe fails the suite.
- **Slice 6, `GET /audit` is compliance-only** (not admin), per least privilege. Audit ids are sequential integers because the trail is ordered and keyset-paginated on them.

