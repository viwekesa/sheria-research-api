# API contract (draft v0.1)

Source of truth moves to the backend's exported `openapi.json` once it exists. Until then this document is the contract. Base path: `/api/v1`. JSON everywhere. Auth: `Authorization: Bearer <JWT>`. Roles: `advocate`, `admin`, `compliance`. The firm is taken from the token, never from the body.

## Conventions

- IDs are UUIDs. Timestamps are UTC ISO-8601 strings.
- Errors are `application/problem+json`: `{ "type": "run.not_found", "title": "...", "status": 404, "detail": "...", "instance": "/api/v1/runs/..." }`.
- Lists use cursor pagination: `?limit=20&cursor=...` returning `{ "items": [...], "next_cursor": "..."|null }`.
- Stable error `type` codes so far: `auth.unauthorized` (401), `auth.forbidden` (403), `request.validation` (422, with `errors: [{loc, msg, type}]` and never the input values), `route.not_found` (404), `route.method_not_allowed` (405), `server.error` (500, generic). Domain codes such as `run.not_found` arrive with their slices. Every response carries an `X-Request-ID` header.
- More stable error types: `run.not_found` (404; also returned for another user's or firm's run, never 403), `run.invalid_state` (409), `run.expired` (409, the outbound approval timed out and the run is now `expired`), `idempotency.key_reuse` (422), `request.invalid_cursor` (422), `model.not_configured` (503), `db.not_configured` (503).
- Runs are visible only to the advocate who created them; only the `advocate` role may use the run endpoints.
- `Idempotency-Key` (1-200 chars of `[A-Za-z0-9_.:-]`) is accepted on `/outbound` and `/cancel`. A repeat of the same request returns the original response with `Idempotent-Replay: true` and has no further effect; the same key with a different request is 422.
- `Run.note` is `null` until the run completes, then holds the final note (identical to `GET /runs/{id}/note`). `Run.pending_approvals` lists the undecided approvals while the run is `awaiting_authority_approval`. `Run.expires_at` is the outbound deadline while awaiting outbound approval and the earliest pending approval deadline while awaiting authority approvals.
- Authority sign-off: `POST /runs/{id}/authorities/{approval_id}` takes `{decision: approve|deny, note?}`; `POST /runs/{id}/authorities/batch` takes `{decisions: [{approval_id, decision, note?}]}` (1-50, no repeats; all-or-nothing). The run resumes only when every approval of the model's turn is decided; all tool results then go back to the model in one message, in the order requested. Unanswered approvals expire to **deny** at `expires_at` (the run continues and the model is told not to rely on the authority). Errors: `approval.not_found` (404), `approval.already_decided` (409), `approval.expired` (409, the expiry is kept), `run.invalid_state` (409), `run.not_completed` (409, note requested too early). Notes are kept in the audit trail and never logged.
- `GET /runs/{id}/note?format=json` returns `{markdown, authorities[], citation_audit[], disclaimer}`. `citation_audit` rows are `VERIFIED` (opened and approved), `PARTIAL` (opened, not approved) or `UNVERIFIED` (never opened, a possible hallucination). `format=docx` is not built yet (422).
- `POST /runs/{id}/outbound` with `send` returns immediately with `status: running`; the run advances in the background and the client polls `GET /runs/{id}` or follows `GET /runs/{id}/events`.
- `GET /health` and `GET /me` live under the base path (`/api/v1/health`, `/api/v1/me`).
- State-changing POSTs that approve or deny accept an `Idempotency-Key` header; repeats return the original result.
- The raw question text is never stored or logged by the server (see Checkpoint 1).

## Types

```ts
type RunStatus =
  | "awaiting_outbound_approval"
  | "running"
  | "awaiting_authority_approval"
  | "completed" | "cancelled" | "failed" | "expired";

type CitationStatus = "VERIFIED" | "PARTIAL" | "UNVERIFIED";

interface Redaction { label: "KRA_PIN" | "EMAIL" | "PHONE" | "ID_NUMBER"; count: number }

interface Run {
  id: string;
  status: RunStatus;
  matter_ref: string | null;
  redacted_question: string;           // the only form of the question the server keeps
  redactions: Redaction[];
  pending_approvals: Approval[];
  note: ResearchNote | null;           // present when status = "completed"
  failure_reason: string | null;
  created_at: string; updated_at: string;
  expires_at: string | null;           // when the current pending step expires to deny
}

interface Approval {
  id: string;
  kind: "authority";
  case: { citation: string; title: string; court: string; weight: string };
  proposition: string;
  quoted_passage: string;              // already verified verbatim by the server
  relevance: string;
  expires_at: string;
}

interface ResearchNote {
  markdown: string;
  authorities: Array<{ citation: string; proposition: string; quote: string; note: string }>;
  citation_audit: Array<{ citation: string; status: CitationStatus }>;
  disclaimer: string;                  // always shown by the client
}

interface CaseSummary {
  citation: string; title: string; court: string; year: number;
  weight: string; snippet?: string; relevance_score?: number;
}
```

## Endpoints

### Runs

| Endpoint | Request | Response |
|---|---|---|
| `POST /runs` | `{ "question": string, "matter_ref"?: string }` | `201 Run` with `status = awaiting_outbound_approval`, `redacted_question`, `redactions`. **Checkpoint 1 starts here.** |
| `POST /runs/{id}/outbound` | `{ "decision": "send" \| "edit" \| "cancel", "revised_question"?: string }` | `200 Run`. `send` moves to `running`. `edit` re-redacts the revised text and stays in `awaiting_outbound_approval`. `cancel` moves to `cancelled`. |
| `GET /runs/{id}` | none | `200 Run` |
| `GET /runs` | filters: `status`, `matter_ref`, `from`, `to`, pagination | `200 { items: Run[], next_cursor }` |
| `POST /runs/{id}/authorities/{approval_id}` | `{ "decision": "approve" \| "deny", "note"?: string }` | `200 Run`. **Checkpoint 2.** Run resumes once all pending approvals in the turn are decided. |
| `POST /runs/{id}/authorities/batch` | `{ "decisions": [{ "approval_id", "decision", "note"? }] }` | `200 Run` |
| `POST /runs/{id}/cancel` | none | `200 Run` |
| `GET /runs/{id}/note` | query `format=json\|docx` | `200 ResearchNote` or a `.docx` download. **Checkpoint 3 data** is in `citation_audit`. |
| `GET /runs/{id}/events` | SSE stream | events below |

### SSE events (`GET /runs/{id}/events`)

`event:` name with a JSON `data:` payload. The `id:` of each event is its resume point: reconnect with the `Last-Event-ID` header and only later events are sent (nothing is repeated or missed). Rules:

- Auth is the normal bearer header, so use a fetch-based SSE client (the browser `EventSource` cannot set headers). Only the advocate who created the run may follow it; anyone else gets `404 run.not_found`. A malformed `Last-Event-ID` is `422 request.invalid_cursor`.
- Connecting replays everything from the start (or after `Last-Event-ID`), then follows live. The stream closes after the run's last event (`run.completed`, `run.failed`, or a `run.status` of `cancelled` or `expired`) and also after a server time limit (`SSE_MAX_STREAM_SECONDS`, default 900) while a run is still waiting. A stream that ends without a final event means reconnect.
- The server sends `retry: 3000` and a `: keepalive` comment while idle.
- Events carry ids, statuses, citations and the already-verified quotes. They never carry the question text, and search progress is generic ("Searching the corpus") because the model's query is derived from the question.
- Events are stored (`run_events`) in the same transaction as the change they describe. A run created before the events table existed has none.

| Event | Payload |
|---|---|
| `run.status` | `{ "status": RunStatus }` |
| `run.progress` | `{ "message": string }`, for example "Reading [2021] KECA 100 (KLR)" |
| `approval.requested` | `Approval` |
| `approval.resolved` | `{ "approval_id": string, "decision": "approve" \| "deny" \| "expired" }` |
| `run.completed` | `{ "run_id": string }` |
| `run.failed` | `{ "reason": string }` |

### Cases (no AI)

Roles: `advocate` and `admin` (not `compliance`). Only the firm in the token is searched, the same per-firm corpus the model reads. `GET /cases` with a non-empty `query` is keyword search, best match first (`snippet` and `relevance_score` set); without `query` it lists newest year first. `limit` is 1-50 (default 20). `court` is case-insensitive. A cursor from a search cannot be used on a list and vice versa (`422 request.invalid_cursor`). A citation that is unknown, or belongs to another firm, is `404 case.not_found`. `GET /cases/{citation}/context` matches the quote ignoring case, spacing and curly quotes, returns the passage in the judgment's own wording, and gives `404 quote.not_found` (never echoing the quote) if it is absent; `quote` must be 20-2000 characters. Search text is never logged.

| Endpoint | Response |
|---|---|
| `GET /cases?query=&court=&year_from=&year_to=&limit=&cursor=` | `{ items: CaseSummary[], next_cursor }` |
| `GET /cases/{citation}` | `{ citation, title, court, year, weight, text }` (URL-encode the citation) |
| `GET /cases/{citation}/context?quote=...` | `{ before: string, match: string, after: string }`, the passage in context for the approval card |

### Admin and compliance

| Endpoint | Role | Purpose |
|---|---|---|
| `POST /admin/corpus` | admin | Multipart upload (field `files`, repeatable) of `.txt` judgments; returns `{ results: [{ filename, status, citation, reason, warnings }], counts }` |
| `GET /admin/corpus/stats` | admin | `{ total, by_court: [{ court_code, court, count }], by_year: [{ year, count }], recent_skipped: [{ filename, reason, at }] }` |
| `GET /audit?run_id=&actor=&event=&from=&to=&limit=&cursor=` | compliance | `{ items: [{ id, ts, actor, run_id, event, detail }], next_cursor }`, newest first |

**Corpus upload.** Every file gets its own result, so one bad file never blocks the rest. `status` is `ingested`, `skipped_no_citation` (no neutral citation such as `[2021] KECA 100 (KLR)` anywhere in the text), `duplicate` (the firm already holds that citation; the original is kept, never replaced) or `rejected` with a `reason`: `not_txt`, `too_large` (over `MAX_UPLOAD_BYTES`, default 5,000,000), `not_utf8`, `not_text` (binary) or `storage_error`. `warnings` may contain `unrecognised_court_code`: the judgment loads, but its weight reads "check manually". More than `MAX_UPLOAD_FILES` files (default 50) is `422 upload.too_many_files`, and an upload with no files is `422`. Filenames are reduced to their last path segment. Duplicates are per firm: another firm holding the same citation is never revealed. The server never fetches a judgment from anywhere; this endpoint is the only way one enters. Cap the request body size at the reverse proxy as well. Each ingested or skipped file is audited (`case_ingested`, `case_skipped`) with the admin who did it.

**Audit.** Roles: `compliance` only (an `admin` gets 403). Always the token's firm. `actor` is a user id or `system` (background work); `event` is an event name such as `authority_approved`; `from` and `to` are ISO-8601 (a timestamp with no zone is read as UTC). `id` is a sequential integer, not a UUID, and `limit` is 1-200 (default 50). The detail holds redacted text, citations and advocates' notes, never the raw question. The trail is read-only through the API.

### Meta

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness, no auth |
| `GET /me` | `{ id, name, role, firm: { id, name } }` |

## Lifecycle at a glance

```
POST /runs ──► awaiting_outbound_approval ──(send)──► running ──► awaiting_authority_approval
                      │  (edit: stays)                    ▲                │ (all decided)
                      └─(cancel)► cancelled               └────────────────┘
                                                          running ──► completed | failed | expired
```

Approvals not decided by `expires_at` are treated as **denied**.
