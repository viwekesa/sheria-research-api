import json
from datetime import timedelta
from typing import Any

import pytest
from conftest import CollectingAudit, FakeClient, FakeClock, response, text, tool_use
from kenya_case_research import LocalCorpus
from kenya_case_research.machine import (
    RunConfig,
    advance,
    cancel,
    expire_overdue,
    resolve_approvals,
    start,
)
from kenya_case_research.state import (
    ApprovalDecision,
    Decision,
    InvalidTransition,
    RunState,
    RunStatus,
    UnknownApproval,
)

QUOTE_A = "A director is not personally liable for the debts of the company"
QUOTE_B = "Directors owe fiduciary duties to the company"
CITE_A = "[2021] KECA 100 (KLR)"
CITE_B = "[2019] KEHC 555 (KLR)"


def save(id: str, cite: str = CITE_A, quote: str = QUOTE_A) -> dict[str, Any]:
    return tool_use(
        id, "save_authority", citation=cite, proposition="p", quoted_passage=quote, relevance="r"
    )


class Env:
    def __init__(self, corpus: LocalCorpus, turns: list[Any]) -> None:
        self.corpus = corpus
        self.client = FakeClient(turns)
        self.clock = FakeClock()
        self.audit = CollectingAudit()
        self.cfg = RunConfig()

    def advance(self, state: RunState, **kw: Any) -> RunState:
        return advance(
            state,
            client=self.client,
            source=self.corpus,
            audit=self.audit,
            clock=self.clock,
            cfg=self.cfg,
            **kw,
        )


def user_results(state: RunState) -> list[dict[str, Any]]:
    last = state.messages[-1]
    assert last["role"] == "user"
    return list(last["content"])


def two_pending(corpus: LocalCorpus) -> tuple[Env, RunState]:
    env = Env(
        corpus,
        [
            response(
                "tool_use",
                tool_use("r1", "read_case", citation=CITE_A),
                tool_use("r2", "read_case", citation=CITE_B),
            ),
            response(
                "tool_use",
                save("s1"),
                save("s2", CITE_B, QUOTE_B),
                tool_use("q", "search_cases", query="veil"),
            ),
            response("end_turn", text(f"See {CITE_A}.")),
        ],
    )
    state = env.advance(start("q"))
    assert state.status is RunStatus.AWAITING_AUTHORITY_APPROVAL
    return env, state


def test_state_json_roundtrip(corpus: LocalCorpus) -> None:
    _, state = two_pending(corpus)
    restored = RunState.from_json(json.loads(json.dumps(state.to_json())))
    assert restored == state


def test_multi_tool_use_waits_for_all_decisions(corpus: LocalCorpus) -> None:
    env, state = two_pending(corpus)
    assert len(state.pending) == 2 and len(env.client.calls) == 2
    first, second = state.pending

    state = resolve_approvals(
        state, [ApprovalDecision(first.id, Decision.APPROVE)], audit=env.audit, clock=env.clock
    )
    assert state.status is RunStatus.AWAITING_AUTHORITY_APPROVAL
    env.advance(state)  # still waiting: must not call the model
    assert len(env.client.calls) == 2

    state = resolve_approvals(
        state,
        [ApprovalDecision(second.id, Decision.DENY, "wrong")],
        audit=env.audit,
        clock=env.clock,
    )
    assert state.status is RunStatus.RUNNING
    state = env.advance(state)
    assert state.status is RunStatus.COMPLETED and len(env.client.calls) == 3

    results = [b for b in env.client.calls[2][-1]["content"]]
    assert [r["tool_use_id"] for r in results] == ["s1", "s2", "q"]
    assert [r["is_error"] for r in results] == [False, True, False]
    assert "Do not rely" in results[1]["content"]
    assert [s.key for s in state.saved] == ["[2021] KECA 100"]


def test_results_returned_in_one_user_message(corpus: LocalCorpus) -> None:
    env, state = two_pending(corpus)
    decisions = [ApprovalDecision(p.id, Decision.APPROVE) for p in state.pending]
    state = resolve_approvals(state, decisions, audit=env.audit, clock=env.clock)
    assert [m["role"] for m in state.messages] == ["user", "assistant", "user", "assistant", "user"]
    assert len(user_results(state)) == 3


def test_fabricated_quote_creates_no_approval(corpus: LocalCorpus) -> None:
    env = Env(
        corpus,
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE_A)),
            response(
                "tool_use",
                save("bad", quote="this sentence was invented by the model"),
                save("good"),
            ),
        ],
    )
    state = env.advance(start("q"))
    assert [p.tool_use_id for p in state.pending] == ["good"]
    assert state.turn_results["bad"]["is_error"] is True
    assert "verbatim" in state.turn_results["bad"]["content"]
    assert "quote_not_found" in env.audit.names


def test_read_and_save_same_turn_rejected(corpus: LocalCorpus) -> None:
    env = Env(
        corpus,
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE_A), save("s")),
            response("end_turn", text("done")),
        ],
    )
    state = env.advance(start("q"))
    assert state.status is RunStatus.COMPLETED and state.saved == []
    results = user_results_at(env, 1)
    assert results[1]["is_error"] and "read_case" in results[1]["content"]


def user_results_at(env: Env, call: int) -> list[dict[str, Any]]:
    return list(env.client.calls[call][-1]["content"])


def test_expired_approval_treated_as_deny(corpus: LocalCorpus) -> None:
    env = Env(
        corpus,
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE_A)),
            response("tool_use", save("s")),
            response("end_turn", text("done")),
        ],
    )
    state = env.advance(start("q"))
    assert state.status is RunStatus.AWAITING_AUTHORITY_APPROVAL

    state = expire_overdue(state, audit=env.audit, clock=env.clock)
    assert state.status is RunStatus.AWAITING_AUTHORITY_APPROVAL  # not overdue yet

    env.clock.advance(env.cfg.approval_ttl + timedelta(seconds=1))
    state = expire_overdue(state, audit=env.audit, clock=env.clock)
    assert state.status is RunStatus.RUNNING and state.saved == []
    assert state.decisions[state.pending[0].id].decision is Decision.EXPIRED
    result = user_results(state)[0]
    assert result["is_error"] and "expired" in result["content"]
    assert "authority_expired" in env.audit.names


def test_recover_from_assistant_message_with_unanswered_tools(corpus: LocalCorpus) -> None:
    env1 = Env(corpus, [response("tool_use", tool_use("r", "read_case", citation=CITE_A))])
    snapshots: list[dict[str, Any]] = []

    def crash(state: RunState) -> None:
        snapshots.append(json.loads(json.dumps(state.to_json())))
        raise RuntimeError("process died")

    with pytest.raises(RuntimeError):
        env1.advance(start("q"), checkpoint=crash)
    assert len(env1.client.calls) == 1

    recovered = RunState.from_json(snapshots[0])
    env2 = Env(corpus, [response("end_turn", text("done"))])
    state = env2.advance(recovered)
    assert state.status is RunStatus.COMPLETED
    assert len(env2.client.calls) == 1
    assert env1.client.calls != [] and len(env1.client.calls) == 1
    assert env2.client.calls[0][-1]["content"][0]["tool_use_id"] == "r"


def test_checkpoint_called_after_every_step(corpus: LocalCorpus) -> None:
    env = Env(
        corpus,
        [
            response("tool_use", tool_use("a", "search_cases", query="veil")),
            response("end_turn", text("done")),
        ],
    )
    seen: list[int] = []
    env.advance(start("q"), checkpoint=lambda s: seen.append(len(s.messages)))
    assert seen == [2, 3, 4]


def test_end_turn_completes(corpus: LocalCorpus) -> None:
    env = Env(corpus, [response("end_turn", text("Final "), text("answer"))])
    state = env.advance(start("q"))
    assert state.status is RunStatus.COMPLETED and state.final_text == "Final answer"
    assert "run_completed" in env.audit.names


def test_unexpected_stop_reason_fails(corpus: LocalCorpus) -> None:
    env = Env(corpus, [response("max_tokens", text("cut off"))])
    state = env.advance(start("q"))
    assert state.status is RunStatus.FAILED
    assert state.failure_reason == "unexpected_stop_reason:max_tokens"


def test_max_turns_backstop_fails(corpus: LocalCorpus) -> None:
    env = Env(
        corpus,
        [response("tool_use", tool_use(str(i), "search_cases", query="veil")) for i in range(5)],
    )
    env.cfg = RunConfig(max_turns=3)
    state = env.advance(start("q"))
    assert state.status is RunStatus.FAILED and state.failure_reason == "max_turns_reached"
    assert len(env.client.calls) == 3


def test_unknown_tool_fails_closed(corpus: LocalCorpus) -> None:
    env = Env(
        corpus,
        [
            response("tool_use", tool_use("x", "run_shell", cmd="ls")),
            response("end_turn", text("done")),
        ],
    )
    env.advance(start("q"))
    result = user_results_at(env, 1)[0]
    assert result["is_error"] and "Unknown tool" in result["content"]


def test_cancel_denies_pending_and_terminates(corpus: LocalCorpus) -> None:
    env, state = two_pending(corpus)
    state = cancel(state, audit=env.audit, clock=env.clock)
    assert state.status is RunStatus.CANCELLED
    assert all(d.decision is Decision.DENY for d in state.decisions.values())
    assert len(state.decisions) == 2 and "run_cancelled" in env.audit.names
    with pytest.raises(InvalidTransition):
        cancel(state, audit=env.audit, clock=env.clock)


def test_resolve_rejects_bad_input(corpus: LocalCorpus) -> None:
    env, state = two_pending(corpus)
    kw: dict[str, Any] = {"audit": env.audit, "clock": env.clock}
    with pytest.raises(UnknownApproval):
        resolve_approvals(state, [ApprovalDecision("nope", Decision.APPROVE)], **kw)
    pid = state.pending[0].id
    state = resolve_approvals(state, [ApprovalDecision(pid, Decision.APPROVE)], **kw)
    with pytest.raises(InvalidTransition):
        resolve_approvals(state, [ApprovalDecision(pid, Decision.DENY)], **kw)


def test_resolve_is_atomic_when_one_decision_invalid(corpus: LocalCorpus) -> None:
    env, state = two_pending(corpus)
    good = ApprovalDecision(state.pending[0].id, Decision.APPROVE)
    with pytest.raises(UnknownApproval):
        resolve_approvals(
            state,
            [good, ApprovalDecision("nope", Decision.APPROVE)],
            audit=env.audit,
            clock=env.clock,
        )
    assert state.decisions == {}


def test_advance_on_terminal_state_is_noop(corpus: LocalCorpus) -> None:
    env = Env(corpus, [response("end_turn", text("done"))])
    state = env.advance(start("q"))
    env.advance(state)
    assert len(env.client.calls) == 1


def test_audit_events_emitted_per_transition(corpus: LocalCorpus) -> None:
    env, state = two_pending(corpus)
    decisions = [ApprovalDecision(p.id, Decision.APPROVE) for p in state.pending]
    state = resolve_approvals(state, decisions, audit=env.audit, clock=env.clock)
    env.advance(state)
    names = env.audit.names
    assert names.count("read") == 2 and names.count("approval_requested") == 2
    assert names.count("authority_approved") == 2 and names[-1] == "run_completed"
