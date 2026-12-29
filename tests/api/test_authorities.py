"""Checkpoint 2 (authority sign-off) and Checkpoint 3 (the note with its citation audit)."""

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from kenya_case_research.testing import response, text, tool_use
from sqlalchemy import text as sql
from structlog.testing import capture_logs

from app.db.runs import SystemRunStore
from tests.conftest import USER_A, RunEnv, auth
from tests.helpers import (
    CITE_A,
    QUOTE_A,
    RUNS,
    audit,
    awaiting_run,
    create_and_send,
    decide,
    events,
    get_run,
    save,
    two_authority_script,
)


def test_pending_approvals_are_exposed_in_tool_order(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    _, pending = awaiting_run(env)
    assert [p["proposition"] for p in pending] == ["prop s1", "prop s2"]
    assert all(p["kind"] == "authority" and p["expires_at"] for p in pending)


def test_run_resumes_only_when_all_decided_and_results_return_together(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    assert len(env.model.calls) == 2

    first = decide(env, run_id, pending[0]["id"], "approve", note="on point")
    assert first.status_code == 200 and first.json()["status"] == "awaiting_authority_approval"
    assert [p["id"] for p in first.json()["pending_approvals"]] == [pending[1]["id"]]
    assert len(env.model.calls) == 2  # still waiting: the model is not called yet

    second = decide(env, run_id, pending[1]["id"], "deny", note="wrong court")
    assert second.json()["status"] == "running"  # resumed; the background task then finishes
    done = get_run(env, run_id)
    assert done["status"] == "completed" and len(env.model.calls) == 3

    last_user = env.model.calls[2][-1]
    assert last_user["role"] == "user"
    results = last_user["content"]
    assert [r["tool_use_id"] for r in results] == ["s1", "s2", "q"]  # original order, one message
    assert [r["is_error"] for r in results] == [False, True, False]
    assert "Do not rely" in results[1]["content"] and "wrong court" in results[1]["content"]


def test_batch_decides_everything_in_one_request(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    body = {
        "decisions": [
            {"approval_id": pending[0]["id"], "decision": "approve"},
            {"approval_id": pending[1]["id"], "decision": "approve", "note": "ok"},
        ]
    }
    r = env.client.post(f"{RUNS}/{run_id}/authorities/batch", json=body, headers=auth())
    assert r.status_code == 200 and r.json()["status"] == "running"
    assert get_run(env, run_id)["status"] == "completed" and len(env.model.calls) == 3
    assert events(env, run_id).count("authority_approved") == 2


def test_note_carries_authorities_and_the_citation_audit(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    decide(env, run_id, pending[0]["id"], "approve", note="on point")
    decide(env, run_id, pending[1]["id"], "deny")

    note = env.client.get(f"{RUNS}/{run_id}/note", headers=auth()).json()
    assert note["markdown"].startswith("See [2021] KECA 100")
    assert [(a["citation"], a["quote"], a["note"]) for a in note["authorities"]] == [
        (CITE_A, QUOTE_A, "on point")
    ]
    status = {r["citation"]: r["status"] for r in note["citation_audit"]}
    assert status == {
        "[2021] KECA 100": "VERIFIED",  # opened and approved
        "[2019] KEHC 555": "PARTIAL",  # opened, but the advocate denied it
        "[2020] KEHC 9": "UNVERIFIED",  # never opened: possible hallucination
    }
    assert "not legal advice" in note["disclaimer"]
    assert "subsequent history" in note["disclaimer"].lower()
    assert get_run(env, run_id)["note"] == note  # the run embeds the same note


def test_note_not_available_before_completion(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    r = env.client.get(f"{RUNS}/{run_id}/note", headers=auth())
    assert r.status_code == 409 and r.json()["type"] == "run.not_completed"
    assert env.client.get(f"{RUNS}/{run_id}/note?format=docx", headers=auth()).status_code == 422


def test_fabricated_quote_never_reaches_the_advocate(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE_A)),
            response(
                "tool_use",
                save("bad", quote="this sentence was invented by the model"),
                save("good"),
            ),
            response("end_turn", text("done")),
        ]
    )
    run_id, pending = awaiting_run(env)
    assert [p["proposition"] for p in pending] == ["prop good"]  # the invented quote is absent
    decide(env, run_id, pending[0]["id"], "approve")
    results = env.model.calls[2][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["bad", "good"]
    assert results[0]["is_error"] and "verbatim" in results[0]["content"]
    assert "quote_not_found" in events(env, run_id)


def test_read_and_save_in_one_turn_is_rejected(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE_A), save("s")),
            response("end_turn", text("done")),
        ]
    )
    run_id = create_and_send(env)
    run = get_run(env, run_id)
    assert run["status"] == "completed" and run["pending_approvals"] == []
    assert "read_case" in env.model.calls[1][-1]["content"][1]["content"]


# --- expiry ----------------------------------------------------------------------------------


def test_unanswered_approvals_expire_to_deny_and_the_run_continues(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    env.clock.advance(timedelta(hours=25))
    swept = env.app.state.services.sweeper.run_once()
    assert swept.approvals_expired == 1 and swept.runs_advanced == 1

    done = get_run(env, run_id)
    assert done["status"] == "completed" and done["note"]["authorities"] == []
    results = env.model.calls[2][-1]["content"]
    assert all(r["is_error"] for r in results[:2])
    assert "expired" in results[0]["content"] and "Do not rely" in results[0]["content"]
    assert events(env, run_id).count("authority_expired") == 2
    assert {r["status"] for r in done["note"]["citation_audit"]} == {"PARTIAL", "UNVERIFIED"}


def test_a_late_decision_is_refused_and_the_expiry_is_kept(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    env.clock.advance(timedelta(hours=25))
    r = decide(env, run_id, pending[0]["id"], "approve")
    assert r.status_code == 409 and r.json()["type"] == "approval.expired"
    # nothing was approved, and the expiry itself was persisted
    assert get_run(env, run_id)["status"] == "running"
    assert events(env, run_id).count("authority_expired") == 2
    env.app.state.services.sweeper.run_once()  # picks the stranded run up and finishes it
    done = get_run(env, run_id)
    assert done["status"] == "completed" and done["note"]["authorities"] == []


def test_reading_an_overdue_run_shows_the_expiry(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    env.clock.advance(timedelta(hours=25))
    run = get_run(env, run_id)
    assert run["status"] == "running" and run["pending_approvals"] == []


def test_run_expiry_tracks_the_earliest_open_approval(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    run = get_run(env, run_id)
    assert run["expires_at"] == min(p["expires_at"] for p in pending)
    decide(env, run_id, pending[0]["id"], "approve")
    assert get_run(env, run_id)["expires_at"] == pending[1]["expires_at"]


# --- state errors -----------------------------------------------------------------------------


def test_unknown_and_repeated_decisions(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    ghost = decide(env, run_id, "00000000-0000-0000-0000-00000000dead")
    assert ghost.status_code == 404 and ghost.json()["type"] == "approval.not_found"
    assert decide(env, run_id, pending[0]["id"]).status_code == 200
    again = decide(env, run_id, pending[0]["id"], "deny")  # a different request, no key
    assert again.status_code == 409 and again.json()["type"] == "approval.already_decided"


def test_decisions_on_finished_runs_are_409(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    env.client.post(f"{RUNS}/{run_id}/cancel", headers=auth())
    assert get_run(env, run_id)["status"] == "cancelled"
    r = decide(env, run_id, pending[0]["id"])
    assert r.status_code == 409 and r.json()["type"] == "run.invalid_state"
    assert events(env, run_id).count("authority_denied") == 2  # pending approvals denied on cancel
    assert len(env.model.calls) == 2


def test_cancel_while_awaiting_never_calls_the_model_again(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    r = env.client.post(f"{RUNS}/{run_id}/cancel", headers=auth())
    assert r.json()["status"] == "cancelled" and len(env.model.calls) == 2
    env.app.state.services.sweeper.run_once()
    assert len(env.model.calls) == 2


def test_request_validation(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    batch = f"{RUNS}/{run_id}/authorities/batch"
    post = lambda body: env.client.post(batch, json=body, headers=auth())  # noqa: E731
    assert post({"decisions": []}).status_code == 422
    one = {"approval_id": pending[0]["id"], "decision": "approve"}
    assert post({"decisions": [one, one]}).status_code == 422
    assert post({"decisions": [{**one, "decision": "maybe"}]}).status_code == 422
    assert post({"decisions": [{**one, "note": "x" * 2001}]}).status_code == 422
    assert decide(env, run_id, "not-a-uuid").status_code == 422
    assert decide(env, run_id, pending[0]["id"], "approve", note="x" * 2001).status_code == 422
    assert get_run(env, run_id)["status"] == "awaiting_authority_approval"  # nothing applied


def test_a_batch_with_one_bad_id_applies_nothing(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    body = {
        "decisions": [
            {"approval_id": pending[0]["id"], "decision": "approve"},
            {"approval_id": "00000000-0000-0000-0000-00000000dead", "decision": "approve"},
        ]
    }
    r = env.client.post(f"{RUNS}/{run_id}/authorities/batch", json=body, headers=auth())
    assert r.status_code == 404
    assert len(get_run(env, run_id)["pending_approvals"]) == 2 and "authority_approved" not in (
        events(env, run_id)
    )


def test_only_advocates_decide(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    for role in ("admin", "compliance"):
        assert decide(env, run_id, pending[0]["id"], role=role).status_code == 403
    assert (
        env.client.post(
            f"{RUNS}/{run_id}/authorities/{pending[0]['id']}", json={"decision": "approve"}
        ).status_code
        == 401
    )


# --- idempotency and concurrency -------------------------------------------------------------


def test_idempotent_approval_has_one_effect(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    first = decide(env, run_id, pending[0]["id"], key="approve-1")
    second = decide(env, run_id, pending[0]["id"], key="approve-1")
    assert first.status_code == second.status_code == 200
    assert (
        second.headers["idempotent-replay"] == "true" and "idempotent-replay" not in first.headers
    )
    assert second.json() == first.json()
    assert events(env, run_id).count("authority_approved") == 1


def test_idempotent_batch_replay_does_not_resume_twice(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    body = {"decisions": [{"approval_id": p["id"], "decision": "approve"} for p in pending]}
    h = {**auth(), "Idempotency-Key": "batch-1"}
    a = env.client.post(f"{RUNS}/{run_id}/authorities/batch", json=body, headers=h)
    b = env.client.post(f"{RUNS}/{run_id}/authorities/batch", json=body, headers=h)
    assert a.status_code == b.status_code == 200 and b.headers["idempotent-replay"] == "true"
    assert len(env.model.calls) == 3  # one resume, not two


def test_key_reuse_with_a_different_decision_is_422(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    assert decide(env, run_id, pending[0]["id"], "approve", key="k").status_code == 200
    clash = decide(env, run_id, pending[0]["id"], "deny", key="k")
    assert clash.status_code == 422 and clash.json()["type"] == "idempotency.key_reuse"


def test_double_click_with_the_same_key_has_one_effect(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(lambda _: decide(env, run_id, pending[0]["id"], key="same"), range(2))
        )
    assert [r.status_code for r in results] == [200, 200]
    assert events(env, run_id).count("authority_approved") == 1


def test_racing_without_a_key_one_wins_the_other_is_409(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(lambda d: decide(env, run_id, pending[0]["id"], d), ["approve", "deny"])
        )
    assert sorted(r.status_code for r in results) == [200, 409]
    decided = [e for e in events(env, run_id) if e in {"authority_approved", "authority_denied"}]
    assert len(decided) == 1


# --- the resume handshake and the audit trail -------------------------------------------------


def test_the_lease_is_released_while_waiting_for_the_advocate(
    make_env: Callable[..., RunEnv], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The advancer's final save must itself drop the lease. Its later `release` is disabled
    here, because otherwise a quick approval could land in the gap before it and be unable to
    re-claim the run until the lease timed out."""
    monkeypatch.setattr(SystemRunStore, "release", lambda self, run_id, worker: None)
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    with env.engine.connect() as c:
        row = c.execute(sql("select locked_by, lease_until from runs")).one()
    assert row.locked_by is None and row.lease_until is None
    for p in pending:  # approve immediately: the run must resume at once
        decide(env, run_id, p["id"])
    assert get_run(env, run_id)["status"] == "completed"


def test_every_decision_is_audited_with_the_actor(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    decide(env, run_id, pending[0]["id"], "approve", note="a note")
    decide(env, run_id, pending[1]["id"], "deny")
    trail = audit(env, run_id)
    assert [e for e, _ in trail if e.startswith("authority_")] == [
        "authority_approved",
        "authority_denied",
    ]
    assert {a for e, a in trail if e.startswith("authority_")} == {str(USER_A)}
    assert events(env, run_id)[-1] == "run_completed"
    with env.engine.connect() as c:
        detail = c.execute(
            sql("select detail from audit_events where event = 'authority_approved'")
        ).scalar_one()
    assert detail["note"] == "a note" and detail["citation"] == CITE_A


def test_notes_are_audited_but_never_logged(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    secret = "client Wanjiku confidential strategy"
    with capture_logs() as logs:
        run_id, pending = awaiting_run(env)
        decide(env, run_id, pending[0]["id"], "approve", note=secret)
        decide(env, run_id, pending[1]["id"], "deny", note=secret)
    assert secret not in json.dumps(logs, default=str)
    with env.engine.connect() as c:
        assert secret in str(c.execute(sql("select detail from audit_events")).all())
    names = {e["event"] for e in logs}
    assert {"approval_requested", "approval_decided", "authorities_decided"} <= names


def test_a_run_can_need_approval_more_than_once(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE_A)),
            response("tool_use", save("first")),
            response("tool_use", save("second")),
            response("end_turn", text(f"Relied on {CITE_A}.")),
        ]
    )
    run_id, pending = awaiting_run(env)
    decide(env, run_id, pending[0]["id"], "approve")
    again = get_run(env, run_id)
    assert again["status"] == "awaiting_authority_approval"
    assert [p["proposition"] for p in again["pending_approvals"]] == ["prop second"]
    decide(env, run_id, again["pending_approvals"][0]["id"], "approve")
    done = get_run(env, run_id)
    assert done["status"] == "completed" and len(done["note"]["authorities"]) == 2
