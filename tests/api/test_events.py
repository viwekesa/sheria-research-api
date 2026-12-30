"""SSE: replay by Last-Event-ID, the events a run emits, and what they never contain."""

from collections.abc import Callable
from datetime import timedelta

from kenya_case_research.testing import response, tool_use
from kenya_case_research.testing import text as model_text
from sqlalchemy import text

from tests.conftest import USER_A2, RunEnv, auth
from tests.helpers import (
    CITE_A,
    RUNS,
    awaiting_run,
    create_and_send,
    decide,
    names,
    sse,
    two_authority_script,
)


def approve_both(env: RunEnv, run_id: str, approvals: list[dict[str, str]]) -> None:
    for a in approvals:
        assert decide(env, run_id, a["id"]).status_code == 200


def test_full_run_emits_the_documented_events_in_order(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, approvals = awaiting_run(env)
    approve_both(env, run_id, approvals)
    stream = sse(env, run_id)
    assert names(stream) == [
        "status:awaiting_outbound_approval",
        "status:running",
        "run.progress",  # Reading [2021] KECA 100 (KLR)
        "run.progress",  # Reading [2019] KEHC 555 (KLR)
        "run.progress",  # Searching the corpus
        "status:awaiting_authority_approval",
        "approval.requested",
        "approval.requested",
        "approval.resolved",
        "approval.resolved",
        "status:running",
        "status:completed",
        "run.completed",
    ]
    progress = [e["data"]["message"] for e in stream if e["event"] == "run.progress"]
    assert progress == [
        "Reading [2021] KECA 100 (KLR)",
        "Reading [2019] KEHC 555 (KLR)",
        "Searching the corpus",
    ]
    requested = [e["data"] for e in stream if e["event"] == "approval.requested"]
    assert {r["id"] for r in requested} == {a["id"] for a in approvals}
    assert requested[0]["case"]["citation"] and requested[0]["quoted_passage"]
    resolved = [e["data"] for e in stream if e["event"] == "approval.resolved"]
    assert {r["decision"] for r in resolved} == {"approve"}
    assert stream[-1]["data"] == {"run_id": run_id}
    ids = [e["id"] for e in stream]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)


def test_sse_replays_from_last_event_id(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, approvals = awaiting_run(env)
    approve_both(env, run_id, approvals)
    full = sse(env, run_id)
    resumed = sse(env, run_id, last_id=full[4]["id"])
    assert resumed == full[5:]
    assert sse(env, run_id, last_id=full[-1]["id"]) == []  # nothing missed, nothing repeated


def test_resumes_across_a_waiting_run(make_env: Callable[..., RunEnv]) -> None:
    """A client that saw the approvals reconnects after deciding and gets only what is new."""
    env = make_env(two_authority_script())
    run_id, approvals = awaiting_run(env)
    first = sse(env, run_id)  # the stream stays open until the server time limit
    assert names(first)[-3:] == ["status:awaiting_authority_approval"] + ["approval.requested"] * 2
    approve_both(env, run_id, approvals)
    rest = sse(env, run_id, last_id=first[-1]["id"])
    assert names(rest) == [
        "approval.resolved",
        "approval.resolved",
        "status:running",
        "status:completed",
        "run.completed",
    ]


def test_open_stream_ends_at_the_time_limit_without_a_final_event(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    r = env.client.get(f"{RUNS}/{run_id}/events", headers=auth())
    assert r.text.startswith("retry: 3000\n\n")
    assert "run.completed" not in r.text


def test_cancel_emits_status_and_ends_the_stream(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run_id = env.client.post(RUNS, json={"question": "q"}, headers=auth()).json()["id"]
    env.client.post(f"{RUNS}/{run_id}/cancel", headers=auth())
    assert names(sse(env, run_id)) == ["status:awaiting_outbound_approval", "status:cancelled"]


def test_cancel_while_waiting_resolves_the_pending_approvals(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    env.client.post(f"{RUNS}/{run_id}/cancel", headers=auth())
    tail = names(sse(env, run_id))[-3:]
    assert tail == ["approval.resolved", "approval.resolved", "status:cancelled"]


def test_expired_approvals_are_reported_as_expired(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    env.clock.advance(timedelta(hours=25))
    env.app.state.services.sweeper.run_once()
    stream = sse(env, run_id)
    resolved = [e["data"]["decision"] for e in stream if e["event"] == "approval.resolved"]
    assert resolved == ["expired", "expired"]
    assert names(stream)[-2:] == ["status:completed", "run.completed"]


def test_expired_outbound_question_ends_the_stream(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run_id = env.client.post(RUNS, json={"question": "q"}, headers=auth()).json()["id"]
    env.clock.advance(timedelta(hours=25))
    env.app.state.services.sweeper.run_once()
    assert names(sse(env, run_id)) == ["status:awaiting_outbound_approval", "status:expired"]


def test_failed_run_emits_run_failed_with_a_reason_code(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("max_tokens", model_text("cut off"))])
    run_id = create_and_send(env)
    stream = sse(env, run_id)
    assert names(stream)[-2:] == ["status:failed", "run.failed"]
    assert stream[-1]["data"] == {"reason": "unexpected_stop_reason:max_tokens"}


def test_edit_does_not_emit_events(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run_id = env.client.post(RUNS, json={"question": "q"}, headers=auth()).json()["id"]
    env.client.post(
        f"{RUNS}/{run_id}/outbound",
        json={"decision": "edit", "revised_question": "better q"},
        headers=auth(),
    )
    env.client.post(f"{RUNS}/{run_id}/cancel", headers=auth())
    assert names(sse(env, run_id)) == ["status:awaiting_outbound_approval", "status:cancelled"]


def test_events_never_carry_the_question_or_the_search_query(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(
        [
            response("tool_use", tool_use("q", "search_cases", query="SENTINEL-SEARCH-QUERY")),
            response("tool_use", tool_use("r", "read_case", citation=f"junk {CITE_A} junk")),
            response("end_turn", model_text("done")),
        ]
    )
    question = "Advise Wanjiku Kamau of Karen on SENTINEL-QUESTION-TEXT and the veil"
    run_id = create_and_send(env, question)
    stream = sse(env, run_id)
    blob = "\n".join(str(e) for e in stream)
    assert "SENTINEL-SEARCH-QUERY" not in blob and "Wanjiku" not in blob
    assert "SENTINEL-QUESTION-TEXT" not in blob
    assert "Searching the corpus" in blob
    with env.engine.connect() as c:  # the stored events too, not just what the stream sent
        stored = "\n".join(c.execute(text("select r::text from run_events r")).scalars())
    assert stored and "SENTINEL-SEARCH-QUERY" not in stored and "Wanjiku" not in stored
    # A malformed citation never reaches an event verbatim.
    assert "junk" not in blob


def test_invalid_last_event_id_is_rejected(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run_id = env.client.post(RUNS, json={"question": "q"}, headers=auth()).json()["id"]
    for bad in ("abc", "-1", "1.5", "9" * 30):
        r = env.client.get(f"{RUNS}/{run_id}/events", headers={**auth(), "Last-Event-ID": bad})
        assert r.status_code == 422 and r.json()["type"] == "request.invalid_cursor", bad


def test_unknown_run_and_unauthenticated(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    missing = "00000000-0000-0000-0000-000000000999"
    r = env.client.get(f"{RUNS}/{missing}/events", headers=auth())
    assert r.status_code == 404 and r.json()["type"] == "run.not_found"
    assert env.client.get(f"{RUNS}/{missing}/events").status_code == 401
    compliance = env.client.get(f"{RUNS}/{missing}/events", headers=auth(role="compliance"))
    assert compliance.status_code == 403


def test_colleague_in_the_same_firm_cannot_follow_the_run(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run_id = env.client.post(RUNS, json={"question": "q"}, headers=auth()).json()["id"]
    r = env.client.get(f"{RUNS}/{run_id}/events", headers=auth(user=USER_A2))
    assert r.status_code == 404
