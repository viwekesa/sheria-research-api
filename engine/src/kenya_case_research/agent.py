"""Console driver: runs the state machine and asks the advocate via `input_fn`."""

from collections.abc import Callable

from . import config
from .anthropic_client import AnthropicModelClient
from .audit import JsonlAuditSink
from .audit_report import citation_audit, render_text
from .authority_prompt import console_decisions
from .checkpoints import sanitize_query
from .machine import RunConfig, advance, resolve_approvals, start
from .ports import AuditSink, Clock, ModelClient, SystemClock
from .sources import CaseSource
from .state import RunStatus

_FAILURES = {"max_turns_reached": "Stopped: max turns reached."}


def run(
    question: str,
    source: CaseSource,
    *,
    client: ModelClient | None = None,
    input_fn: Callable[[str], str] = input,
    model: str | None = None,
    max_turns: int | None = None,
    audit: AuditSink | None = None,
    clock: Clock | None = None,
) -> str:
    """Run one research task. `client` and `input_fn` are injectable for testing."""
    sink = audit or JsonlAuditSink()
    clock = clock or SystemClock()
    safe_question = sanitize_query(question, input_fn, sink)  # Checkpoint 1
    if safe_question is None:
        return "Cancelled before anything was sent."

    model_client = client or AnthropicModelClient(model or config.model())
    cfg = RunConfig(max_turns=max_turns or config.MAX_TURNS)
    state = start(safe_question)

    def step() -> None:
        advance(state, client=model_client, source=source, audit=sink, clock=clock, cfg=cfg)

    step()
    while state.status is RunStatus.AWAITING_AUTHORITY_APPROVAL:  # Checkpoint 2
        resolve_approvals(state, console_decisions(state, input_fn), audit=sink, clock=clock)
        step()

    if state.status is RunStatus.COMPLETED:
        final = state.final_text or ""
        return final + "\n" + render_text(citation_audit(state, final))  # Checkpoint 3
    reason = state.failure_reason or state.status.value
    if reason.startswith("unexpected_stop_reason:"):
        return f"Stopped early: {reason.split(':', 1)[1]}"
    return _FAILURES.get(reason, f"Stopped: {reason}")
