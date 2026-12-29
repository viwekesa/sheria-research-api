"""The resumable run state machine.

`advance` runs until a human is needed (or the run ends) and returns; nothing blocks.
Persist the returned state, then call `resolve_approvals` / `expire_overdue` / `advance`
again when the human responds. Re-advancing a persisted state is always safe.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from . import config
from .logs import get_logger
from .ports import AuditEvent, AuditSink, Clock, ModelClient
from .prompts import SYSTEM_PROMPT, TOOLS
from .sources import CaseSource
from .state import (
    TERMINAL,
    ApprovalDecision,
    Decision,
    InvalidTransition,
    RunState,
    RunStatus,
    SavedAuthority,
    UnknownApproval,
)
from .tools import NeedsApproval, Result, ToolExecutor, tool_result

Checkpoint = Callable[[RunState], None]
log = get_logger(__name__)


@dataclass(frozen=True)
class RunConfig:
    max_turns: int = config.MAX_TURNS  # runaway backstop only; stop_reason ends the loop
    approval_ttl: timedelta = timedelta(hours=24)
    search_limit: int = config.SEARCH_LIMIT
    chunk_chars: int = config.CHUNK_CHARS


def start(redacted_question: str) -> RunState:
    """Begin a run from the advocate-approved, redacted question."""
    log.info("run_started", question_chars=len(redacted_question))
    return RunState(
        status=RunStatus.RUNNING,
        redacted_question=redacted_question,
        messages=[{"role": "user", "content": redacted_question}],
    )


def advance(
    state: RunState,
    *,
    client: ModelClient,
    source: CaseSource,
    audit: AuditSink,
    clock: Clock,
    cfg: RunConfig,
    checkpoint: Checkpoint | None = None,
) -> RunState:
    """Advance until approvals are needed or the run ends. `checkpoint` is called after
    every durable step so the caller can persist; a crash resumes from the last one."""
    save = checkpoint or (lambda _s: None)
    log.debug("advance_begin", status=state.status.value, turn=state.turn, resumed=state.turn > 0)
    executor = ToolExecutor(
        source,
        audit,
        clock,
        approval_ttl=cfg.approval_ttl,
        search_limit=cfg.search_limit,
        chunk_chars=cfg.chunk_chars,
    )
    while state.status is RunStatus.RUNNING:
        if _unanswered_tool_uses(state) is None:
            if state.turn >= cfg.max_turns:
                _fail(state, "max_turns_reached", audit)
                save(state)
                break
            _model_step(state, client, audit)
            save(state)
            continue
        _run_tools(state, executor, audit)
        if state.pending:
            state.status = RunStatus.AWAITING_AUTHORITY_APPROVAL
            log.info(
                "awaiting_authority_approval",
                turn=state.turn,
                pending=len(state.pending),
                immediate_results=len(state.turn_results),
            )
        else:
            _finish_turn(state)
        save(state)
    return state


def resolve_approvals(
    state: RunState, decisions: Sequence[ApprovalDecision], *, audit: AuditSink, clock: Clock
) -> RunState:
    """Record human decisions. All-or-nothing: an invalid decision changes nothing."""
    _require_awaiting(state)
    open_ids = {p.id for p in state.pending if p.id not in state.decisions}
    seen: set[str] = set()
    for d in decisions:
        if d.approval_id not in state.decisions and d.approval_id not in open_ids:
            raise UnknownApproval(d.approval_id)
        if d.approval_id in state.decisions or d.approval_id in seen:
            raise InvalidTransition(f"approval {d.approval_id} is already decided")
        seen.add(d.approval_id)
    for d in decisions:
        _apply_decision(state, d, audit)
    _finish_if_all_decided(state)
    log.info(
        "approvals_resolved",
        decided=len(decisions),
        remaining=sum(p.id not in state.decisions for p in state.pending),
        status=state.status.value,
    )
    return state


def expire_overdue(state: RunState, *, audit: AuditSink, clock: Clock) -> RunState:
    """Pending approvals past `expires_at` are denied. The run then continues."""
    if state.status is not RunStatus.AWAITING_AUTHORITY_APPROVAL:
        return state
    now = clock.now()
    for p in state.pending:
        if p.id not in state.decisions and p.expires_at <= now:
            _apply_decision(state, ApprovalDecision(p.id, Decision.EXPIRED), audit)
            log.warning("approval_expired", approval_id=p.id, citation=p.citation)
    _finish_if_all_decided(state)
    return state


def cancel(state: RunState, *, audit: AuditSink, clock: Clock) -> RunState:
    if state.status in TERMINAL:
        raise InvalidTransition(f"run is already {state.status.value}")
    for p in state.pending:
        if p.id not in state.decisions:
            d = ApprovalDecision(p.id, Decision.DENY, "run cancelled")
            state.decisions[p.id] = d
            audit.emit(AuditEvent("authority_denied", {"citation": p.citation, "note": d.note}))
    state.status = RunStatus.CANCELLED
    audit.emit(AuditEvent("run_cancelled"))
    log.info("run_cancelled", turn=state.turn, approvals_denied=len(state.decisions))
    return state


# --- internals --------------------------------------------------------------------------


def _require_awaiting(state: RunState) -> None:
    if state.status is not RunStatus.AWAITING_AUTHORITY_APPROVAL:
        raise InvalidTransition(f"run is {state.status.value}, not awaiting approvals")


def _unanswered_tool_uses(state: RunState) -> list[dict[str, Any]] | None:
    """tool_use blocks in a trailing assistant message have no results yet."""
    if not state.messages or state.messages[-1]["role"] != "assistant":
        return None
    blocks = [b for b in state.messages[-1]["content"] if b.get("type") == "tool_use"]
    return blocks or None


def _model_step(state: RunState, client: ModelClient, audit: AuditSink) -> None:
    state.pending.clear()  # the previous turn's approvals are fully resolved by now
    state.decisions.clear()
    resp = client.create(system=SYSTEM_PROMPT, tools=TOOLS, messages=state.messages)
    state.turn += 1
    state.messages.append({"role": "assistant", "content": resp.content})
    log.info(
        "model_step",
        turn=state.turn,
        stop_reason=resp.stop_reason,
        tool_uses=sum(b.get("type") == "tool_use" for b in resp.content),
    )
    if resp.stop_reason == "end_turn":
        state.final_text = "".join(b["text"] for b in resp.content if b.get("type") == "text")
        state.status = RunStatus.COMPLETED
        audit.emit(AuditEvent("run_completed", {"turns": state.turn}))
        log.info(
            "run_completed",
            turns=state.turn,
            authorities_saved=len(state.saved),
            answer_chars=len(state.final_text),
        )
    elif resp.stop_reason != "tool_use":
        _fail(state, f"unexpected_stop_reason:{resp.stop_reason}", audit)
    elif _unanswered_tool_uses(state) is None:
        _fail(state, "tool_use_without_blocks", audit)


def _fail(state: RunState, reason: str, audit: AuditSink) -> None:
    state.status = RunStatus.FAILED
    state.failure_reason = reason
    audit.emit(AuditEvent("run_failed", {"reason": reason, "turns": state.turn}))
    log.error("run_failed", reason=reason, turns=state.turn)


def _run_tools(state: RunState, executor: ToolExecutor, audit: AuditSink) -> None:
    """Execute every tool_use of the turn. Skips ones already handled (re-advance safe)."""
    handled = set(state.turn_results) | {p.tool_use_id for p in state.pending}
    for block in _unanswered_tool_uses(state) or []:
        if block["id"] in handled:
            continue
        outcome = executor.execute(block, state)
        if isinstance(outcome, Result):
            state.turn_results[block["id"]] = outcome.content
        elif isinstance(outcome, NeedsApproval):
            state.pending.append(outcome.request)
            log.info(
                "approval_requested",
                approval_id=outcome.request.id,
                citation=outcome.request.citation,
                expires_at=outcome.request.expires_at.isoformat(),
            )
            audit.emit(
                AuditEvent(
                    "approval_requested",
                    {
                        "approval_id": outcome.request.id,
                        "citation": outcome.request.citation,
                        "expires_at": outcome.request.expires_at.isoformat(),
                    },
                )
            )


def _apply_decision(state: RunState, d: ApprovalDecision, audit: AuditSink) -> None:
    req = next(p for p in state.pending if p.id == d.approval_id)
    state.decisions[d.approval_id] = d
    detail = {"approval_id": req.id, "citation": req.citation, "note": d.note}
    log.info(
        "approval_decided", approval_id=req.id, citation=req.citation, decision=d.decision.value
    )
    if d.decision is Decision.APPROVE:
        state.saved.append(
            SavedAuthority(req.case_key, req.citation, req.proposition, req.quoted_passage, d.note)
        )
        result = tool_result(req.tool_use_id, "Approved and recorded.")
        audit.emit(AuditEvent("authority_approved", detail, actor=d.decided_by or "advocate"))
    elif d.decision is Decision.DENY:
        result = tool_result(
            req.tool_use_id,
            f"The advocate rejected this authority. Note: {d.note or 'none'}. Do not rely on it.",
            True,
        )
        audit.emit(AuditEvent("authority_denied", detail, actor=d.decided_by or "advocate"))
    else:
        result = tool_result(
            req.tool_use_id,
            "No advocate decision was made before the approval expired, "
            "so it is treated as denied. Do not rely on it.",
            True,
        )
        audit.emit(AuditEvent("authority_expired", detail))
    state.turn_results[req.tool_use_id] = result


def _finish_if_all_decided(state: RunState) -> None:
    if all(p.id in state.decisions for p in state.pending):
        _finish_turn(state)


def _finish_turn(state: RunState) -> None:
    """Return every tool_result of the turn together, in tool_use order, in one message."""
    blocks = _unanswered_tool_uses(state) or []
    log.debug("turn_finished", turn=state.turn, results=len(blocks))
    state.messages.append(
        {"role": "user", "content": [state.turn_results[b["id"]] for b in blocks]}
    )
    state.turn_results.clear()
    state.status = RunStatus.RUNNING  # pending/decisions stay readable until the next step
