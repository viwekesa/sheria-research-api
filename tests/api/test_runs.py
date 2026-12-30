import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from kenya_case_research.testing import response, text, tool_use
from sqlalchemy import text as sql
from structlog.testing import capture_logs

from tests.conftest import FIRM_A, USER_A, RunEnv, auth

RUNS = "/api/v1/runs"
QUOTE = "A director is not personally liable for the debts of the company"
CITE = "[2021] KECA 100 (KLR)"
RAW = "Is a director liable? Call 0712345678, PIN A123456789Z, ID 12345678, jane.doe@example.test"


def create(env: RunEnv, question: str = RAW, **kw: Any) -> dict[str, Any]:
    r = env.client.post(RUNS, json={"question": question, **kw}, headers=auth())
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


def send(env: RunEnv, run_id: str, headers: dict[str, str] | None = None) -> Any:
    return env.client.post(
        f"{RUNS}/{run_id}/outbound", json={"decision": "send"}, headers=headers or auth()
    )


def audit_events(env: RunEnv, run_id: str) -> list[str]:
    with env.engine.connect() as c:
        return list(
            c.execute(
                sql("select event from audit_events where run_id = :r order by id"),
                {"r": uuid.UUID(run_id)},
            ).scalars()
        )


def test_create_run_returns_redacted_only(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run = create(env, matter_ref="MAT-001")
    assert run["status"] == "awaiting_outbound_approval" and run["matter_ref"] == "MAT-001"
    assert run["redacted_question"] == (
        "Is a director liable? Call [PHONE], PIN [KRA_PIN], ID [ID_NUMBER], [EMAIL]"
    )
    assert {(r["label"], r["count"]) for r in run["redactions"]} == {
        ("PHONE", 1),
        ("KRA_PIN", 1),
        ("ID_NUMBER", 1),
        ("EMAIL", 1),
    }
    assert run["pending_approvals"] == [] and run["note"] is None and run["expires_at"]
    assert env.model.calls == []  # nothing has left the firm


def test_edit_re_redacts_and_stays_awaiting(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run = create(env)
    r = env.client.post(
        f"{RUNS}/{run['id']}/outbound",
        json={"decision": "edit", "revised_question": "Veil piercing, contact 0722000111"},
        headers=auth(),
    )
    assert r.status_code == 200
    assert r.json()["status"] == "awaiting_outbound_approval"
    assert r.json()["redacted_question"] == "Veil piercing, contact [PHONE]"
    assert env.model.calls == []


def test_send_moves_to_running_and_calls_model_with_redacted_text(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env([response("end_turn", text("No authority found."))])
    run = create(env)
    r = send(env, run["id"])
    assert r.status_code == 200 and r.json()["status"] == "running"
    assert r.json()["expires_at"] is None
    # the in-process background task has now advanced the run
    done = env.client.get(f"{RUNS}/{run['id']}", headers=auth()).json()
    assert done["status"] == "completed"
    assert env.model.calls[0][0]["content"] == run["redacted_question"]
    assert "0712345678" not in str(env.model.calls)


def test_cancel_before_send_never_calls_model(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run = create(env)
    r = env.client.post(f"{RUNS}/{run['id']}/outbound", json={"decision": "cancel"}, headers=auth())
    assert r.json()["status"] == "cancelled" and env.model.calls == []
    again = env.client.post(f"{RUNS}/{run['id']}/cancel", headers=auth())
    assert again.status_code == 409 and again.json()["type"] == "run.invalid_state"


def test_cancel_endpoint_cancels_awaiting_run(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run = create(env)
    r = env.client.post(f"{RUNS}/{run['id']}/cancel", headers=auth())
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert audit_events(env, run["id"]) == ["run_created", "run_cancelled"]


def test_cannot_send_twice(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("end_turn", text("done"))])
    run = create(env)
    assert send(env, run["id"]).status_code == 200
    again = send(env, run["id"])
    assert again.status_code == 409 and again.json()["type"] == "run.invalid_state"
    assert len(env.model.calls) == 1


def test_send_without_model_is_503_and_run_unchanged(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(with_model=False)
    run = create(env)
    r = send(env, run["id"])
    assert r.status_code == 503 and r.json()["type"] == "model.not_configured"
    got = env.client.get(f"{RUNS}/{run['id']}", headers=auth()).json()
    assert got["status"] == "awaiting_outbound_approval"


def test_outbound_expires_to_deny(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("end_turn", text("never used"))])
    run = create(env)
    env.clock.advance(timedelta(hours=25))
    r = send(env, run["id"])
    assert r.status_code == 409 and r.json()["type"] == "run.expired"
    got = env.client.get(f"{RUNS}/{run['id']}", headers=auth()).json()
    assert got["status"] == "expired" and env.model.calls == []
    assert audit_events(env, run["id"]) == ["run_created", "run_expired"]


def test_get_marks_overdue_run_expired(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run = create(env)
    env.clock.advance(timedelta(hours=25))
    got = env.client.get(f"{RUNS}/{run['id']}", headers=auth()).json()
    assert got["status"] == "expired"


def test_each_transition_writes_audit_event(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("end_turn", text("done"))])
    run = create(env)
    env.client.post(
        f"{RUNS}/{run['id']}/outbound",
        json={"decision": "edit", "revised_question": "revised"},
        headers=auth(),
    )
    send(env, run["id"])
    assert audit_events(env, run["id"]) == [
        "run_created",
        "outbound_edited",
        "outbound_approved",
        "run_completed",
    ]
    with env.engine.connect() as c:
        row = c.execute(
            sql("select actor_id, actor_type, firm_id from audit_events where event='run_created'")
        ).one()
    assert (row.actor_id, row.actor_type, row.firm_id) == (USER_A, "user", FIRM_A)


def test_pending_approval_is_exposed_with_case_details(make_env: Callable[..., RunEnv]) -> None:
    save = tool_use(
        "s", "save_authority", citation=CITE, proposition="p", quoted_passage=QUOTE, relevance="r"
    )
    env = make_env(
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE)),
            response("tool_use", save),
        ]
    )
    run = create(env)
    send(env, run["id"])
    got = env.client.get(f"{RUNS}/{run['id']}", headers=auth()).json()
    assert got["status"] == "awaiting_authority_approval"
    (approval,) = got["pending_approvals"]
    assert approval["case"]["title"].startswith("Test Co Ltd v Sample Bank Ltd")
    assert approval["case"]["court"] == "Court of Appeal"
    assert approval["quoted_passage"] == QUOTE and approval["kind"] == "authority"
    assert got["expires_at"] == approval["expires_at"]
    assert set(env.source.firms) == {FIRM_A}  # the corpus is always asked per firm


def test_list_runs_cursor_pagination_and_filters(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    ids = []
    for i in range(5):
        env.clock.advance(timedelta(minutes=1))
        ids.append(
            create(env, f"question {i}", matter_ref="M-EVEN" if i % 2 == 0 else "M-ODD")["id"]
        )
    env.client.post(f"{RUNS}/{ids[0]}/cancel", headers=auth())

    page1 = env.client.get(f"{RUNS}?limit=2", headers=auth()).json()
    assert [r["id"] for r in page1["items"]] == [ids[4], ids[3]] and page1["next_cursor"]
    page2 = env.client.get(f"{RUNS}?limit=2&cursor={page1['next_cursor']}", headers=auth()).json()
    assert [r["id"] for r in page2["items"]] == [ids[2], ids[1]]
    page3 = env.client.get(f"{RUNS}?limit=2&cursor={page2['next_cursor']}", headers=auth()).json()
    assert [r["id"] for r in page3["items"]] == [ids[0]] and page3["next_cursor"] is None

    even = env.client.get(f"{RUNS}?matter_ref=M-EVEN", headers=auth()).json()["items"]
    assert {r["id"] for r in even} == {ids[0], ids[2], ids[4]}
    cancelled = env.client.get(f"{RUNS}?status=cancelled", headers=auth()).json()["items"]
    assert [r["id"] for r in cancelled] == [ids[0]]
    since = env.clock.now() - timedelta(minutes=1, seconds=30)
    recent = env.client.get(RUNS, params={"from": since.isoformat()}, headers=auth()).json()
    assert {r["id"] for r in recent["items"]} == {ids[3], ids[4]}


def test_bad_cursor_and_limits_are_422(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    assert env.client.get(f"{RUNS}?cursor=nonsense", headers=auth()).status_code == 422
    assert env.client.get(f"{RUNS}?limit=0", headers=auth()).status_code == 422
    assert env.client.get(f"{RUNS}?limit=101", headers=auth()).status_code == 422


def test_request_validation(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    post = lambda body: env.client.post(RUNS, json=body, headers=auth())  # noqa: E731
    assert post({"question": ""}).status_code == 422
    assert post({"question": "x" * 10_001}).status_code == 422
    assert post({}).status_code == 422
    run = create(env)
    edit = lambda body: env.client.post(  # noqa: E731
        f"{RUNS}/{run['id']}/outbound", json=body, headers=auth()
    )
    assert edit({"decision": "edit"}).status_code == 422
    assert edit({"decision": "send", "revised_question": "x"}).status_code == 422
    assert edit({"decision": "delete"}).status_code == 422


def test_only_advocates_may_use_runs(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    for role in ("admin", "compliance"):
        r = env.client.post(RUNS, json={"question": "q"}, headers=auth(role=role))
        assert r.status_code == 403
    assert env.client.post(RUNS, json={"question": "q"}).status_code == 401


def test_firm_in_body_is_ignored(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    other = str(uuid.uuid4())
    run = create(env, firm_id=other, created_by=other)
    with env.engine.connect() as c:
        row = c.execute(sql("select firm_id, created_by from runs")).one()
    assert (row.firm_id, row.created_by) == (FIRM_A, USER_A) and run["id"]


def test_idempotent_send_runs_the_model_once(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("end_turn", text("done"))])
    run = create(env)
    headers = {"Idempotency-Key": "send-1"}
    first = send(env, run["id"], headers={**auth(), **headers})
    second = send(env, run["id"], headers={**auth(), **headers})
    assert first.status_code == second.status_code == 200
    assert second.headers["idempotent-replay"] == "true"
    assert "idempotent-replay" not in first.headers
    assert second.json() == first.json()
    assert len(env.model.calls) == 1
    assert audit_events(env, run["id"]).count("outbound_approved") == 1


def test_idempotency_key_reuse_with_different_request_is_422(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env()
    run = create(env)
    h = {**auth(), "Idempotency-Key": "k-1"}
    ok = env.client.post(
        f"{RUNS}/{run['id']}/outbound",
        json={"decision": "edit", "revised_question": "one"},
        headers=h,
    )
    clash = env.client.post(
        f"{RUNS}/{run['id']}/outbound",
        json={"decision": "edit", "revised_question": "two"},
        headers=h,
    )
    assert ok.status_code == 200
    assert clash.status_code == 422 and clash.json()["type"] == "idempotency.key_reuse"


def test_idempotent_cancel_replays(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run = create(env)
    h = {**auth(), "Idempotency-Key": "c-1"}
    a = env.client.post(f"{RUNS}/{run['id']}/cancel", headers=h)
    b = env.client.post(f"{RUNS}/{run['id']}/cancel", headers=h)
    assert a.status_code == b.status_code == 200 and b.headers["idempotent-replay"] == "true"
    assert audit_events(env, run["id"]).count("run_cancelled") == 1


def test_bad_idempotency_key_is_422(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run = create(env)
    r = env.client.post(
        f"{RUNS}/{run['id']}/cancel", headers={**auth(), "Idempotency-Key": "bad key!"}
    )
    assert r.status_code == 422


def test_unknown_run_is_404(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    r = env.client.get(f"{RUNS}/{uuid.uuid4()}", headers=auth())
    assert r.status_code == 404 and r.json()["type"] == "run.not_found"
    assert env.client.get(f"{RUNS}/not-a-uuid", headers=auth()).status_code == 422


def test_run_logs_are_structured_and_question_free(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("end_turn", text("done"))])
    with capture_logs() as logs:
        run = create(env)
        send(env, run["id"])
    names = [e["event"] for e in logs]
    assert {"run_created", "outbound_decided", "run_started", "model_step", "run_completed"} <= set(
        names
    )
    assert "0712345678" not in str(logs)
