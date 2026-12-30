"""GET /audit: compliance-only, firm-scoped, filterable, paginated, and free of raw questions."""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import text as sql

from tests.conftest import USER_A, USER_A2, RunEnv, auth
from tests.helpers import RUNS, awaiting_run, decide, two_authority_script

AUDIT = "/api/v1/audit"
COMPLIANCE = {"role": "compliance"}


def fetch(env: RunEnv, **params: Any) -> dict[str, Any]:
    r = env.client.get(AUDIT, params=params, headers=auth(**COMPLIANCE))
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def busy_firm(env: RunEnv) -> tuple[str, list[dict[str, Any]]]:
    """A run through two authorities (with a note), then a cancelled run by a colleague."""
    run_id, approvals = awaiting_run(env)
    env.clock.advance(timedelta(minutes=5))
    decide(env, run_id, approvals[0]["id"], "approve", note="SYNTHETIC-NOTE kept in the trail")
    decide(env, run_id, approvals[1]["id"], "deny")
    env.clock.advance(timedelta(minutes=5))
    other = env.client.post(RUNS, json={"question": "q"}, headers=auth(user=USER_A2)).json()["id"]
    env.client.post(f"{RUNS}/{other}/cancel", headers=auth(user=USER_A2))
    return run_id, approvals


def test_lists_the_firms_events_newest_first(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, _ = busy_firm(env)
    items = fetch(env)["items"]
    ids = [i["id"] for i in items]
    assert ids == sorted(ids, reverse=True) and len(ids) == len(set(ids)) > 5
    first = items[-1]
    assert first["event"] == "run_created" and first["actor"] == str(USER_A)
    assert first["run_id"] == run_id and first["ts"].startswith("2026-01-01T00:00:00")
    events = {i["event"] for i in items}
    assert {"authority_approved", "authority_denied", "run_cancelled", "run_completed"} <= events
    assert any(i["actor"] == "system" for i in items)  # engine events carry no user


def test_the_advocates_note_is_in_the_trail_and_the_raw_question_is_not(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(two_authority_script())
    env.client.post(
        RUNS,
        json={"question": "Call 0712345678 about PIN A123456789Z please"},
        headers=auth(user=USER_A2),
    )
    busy_firm(env)
    r = env.client.get(AUDIT, params={"limit": 200}, headers=auth(**COMPLIANCE))
    assert "SYNTHETIC-NOTE kept in the trail" in r.text
    assert "0712345678" not in r.text and "A123456789Z" not in r.text


def test_pagination_returns_every_event_exactly_once(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    busy_firm(env)
    everything = [i["id"] for i in fetch(env, limit=200)["items"]]
    seen: list[int] = []
    cursor = None
    while True:
        page = fetch(env, limit=3, **({"cursor": cursor} if cursor else {}))
        assert len(page["items"]) <= 3
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == everything


def test_filters(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, _ = busy_firm(env)
    by_run = fetch(env, run_id=run_id, limit=200)["items"]
    assert by_run and {i["run_id"] for i in by_run} == {run_id}
    only = fetch(env, event="authority_denied", limit=200)["items"]
    assert [i["event"] for i in only] == ["authority_denied"] * len(only) == ["authority_denied"]
    colleague = fetch(env, actor=str(USER_A2), limit=200)["items"]
    assert colleague and {i["actor"] for i in colleague} == {str(USER_A2)}
    system = fetch(env, actor="system", limit=200)["items"]
    assert system and {i["actor"] for i in system} == {"system"}
    late = fetch(env, **{"from": "2026-01-01T00:07:00Z"}, limit=200)["items"]
    early = fetch(env, to="2026-01-01T00:07:00Z", limit=200)["items"]
    assert {i["event"] for i in late} == {"run_created", "run_cancelled"}  # the colleague's
    assert late and early and not {i["id"] for i in late} & {i["id"] for i in early}
    naive = fetch(env, **{"from": "2026-01-01T00:07:00"}, limit=200)["items"]
    assert naive == late  # a timestamp without a zone is read as UTC
    assert fetch(env, run_id="00000000-0000-0000-0000-000000000999")["items"] == []


def test_bad_parameters_are_422(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    for params in (
        {"actor": "not-a-uuid"},
        {"run_id": "nope"},
        {"event": "DROP TABLE"},
        {"limit": 0},
        {"limit": 201},
        {"cursor": "garbage"},
        {"from": "yesterday"},
    ):
        r = env.client.get(AUDIT, params=params, headers=auth(**COMPLIANCE))
        assert r.status_code == 422, params
        assert r.headers["content-type"].startswith("application/problem+json")


def test_only_compliance_may_read(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    assert env.client.get(AUDIT).status_code == 401
    for role in ("advocate", "admin"):
        r = env.client.get(AUDIT, headers=auth(role=role))
        assert r.status_code == 403 and r.json()["type"] == "auth.forbidden"


def test_the_trail_cannot_be_changed_through_the_api(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    for method in ("post", "put", "patch", "delete"):
        r = getattr(env.client, method)(AUDIT, headers=auth(**COMPLIANCE))
        assert r.status_code == 405, method


def test_reading_the_audit_trail_adds_nothing_to_it(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    busy_firm(env)
    with env.engine.connect() as c:
        before = c.execute(sql("select count(*) from audit_events")).scalar_one()
    fetch(env, limit=200)
    with env.engine.connect() as c:
        assert c.execute(sql("select count(*) from audit_events")).scalar_one() == before
