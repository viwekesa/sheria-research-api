"""Another firm, or a colleague in the same firm, can never decide on or read a run's approvals."""

from collections.abc import Callable

import pytest

from tests.conftest import FIRM_A, FIRM_B, USER_A2, USER_B, RunEnv, auth
from tests.helpers import RUNS, awaiting_run, decide, events, get_run, two_authority_script

OTHERS = {
    "other_firm": {"firm": FIRM_B, "user": USER_B},
    "colleague_same_firm": {"user": USER_A2},
}


@pytest.fixture
def waiting(make_env: Callable[..., RunEnv]) -> tuple[RunEnv, str, list[dict[str, str]]]:
    env = make_env(two_authority_script())
    run_id, pending = awaiting_run(env)
    return env, run_id, pending


@pytest.mark.parametrize("who", OTHERS)
def test_cannot_approve_or_deny_anothers_authority(
    waiting: tuple[RunEnv, str, list[dict[str, str]]], who: str
) -> None:
    env, run_id, pending = waiting
    for decision in ("approve", "deny"):
        r = decide(env, run_id, pending[0]["id"], decision, **OTHERS[who])
        assert r.status_code == 404 and r.json()["type"] == "run.not_found"
    assert len(get_run(env, run_id)["pending_approvals"]) == 2  # untouched
    assert "authority_approved" not in events(env, run_id) and len(env.model.calls) == 2


@pytest.mark.parametrize("who", OTHERS)
def test_cannot_batch_decide_on_anothers_run(
    waiting: tuple[RunEnv, str, list[dict[str, str]]], who: str
) -> None:
    env, run_id, pending = waiting
    body = {"decisions": [{"approval_id": p["id"], "decision": "approve"} for p in pending]}
    r = env.client.post(
        f"{RUNS}/{run_id}/authorities/batch", json=body, headers=auth(**OTHERS[who])
    )
    assert r.status_code == 404 and len(env.model.calls) == 2


@pytest.mark.parametrize("who", OTHERS)
def test_cannot_read_anothers_note(
    waiting: tuple[RunEnv, str, list[dict[str, str]]], who: str
) -> None:
    env, run_id, pending = waiting
    for p in pending:
        decide(env, run_id, p["id"])
    assert env.client.get(f"{RUNS}/{run_id}/note", headers=auth()).status_code == 200
    r = env.client.get(f"{RUNS}/{run_id}/note", headers=auth(**OTHERS[who]))
    assert r.status_code == 404 and "markdown" not in r.text


def test_an_approval_id_from_another_run_is_not_found(make_env: Callable[..., RunEnv]) -> None:
    turns = two_authority_script()[:2]  # each run stops at its approvals
    env = make_env(turns + turns)
    run_a, pending_a = awaiting_run(env)
    run_b, _ = awaiting_run(env)
    r = decide(env, run_b, pending_a[0]["id"])  # my own run, but another run's approval
    assert r.status_code == 404 and r.json()["type"] == "approval.not_found"
    assert len(get_run(env, run_a)["pending_approvals"]) == 2


def test_idempotency_keys_do_not_replay_across_tenants(
    waiting: tuple[RunEnv, str, list[dict[str, str]]],
) -> None:
    env, run_id, pending = waiting
    assert decide(env, run_id, pending[0]["id"], key="shared").status_code == 200
    theirs = decide(env, run_id, pending[0]["id"], key="shared", **OTHERS["other_firm"])
    assert theirs.status_code == 404  # never a replay of someone else's stored response


def test_the_corpus_is_always_resolved_for_the_runs_own_firm(
    waiting: tuple[RunEnv, str, list[dict[str, str]]],
) -> None:
    env, run_id, pending = waiting
    for p in pending:
        decide(env, run_id, p["id"])
    assert set(env.source.firms) == {FIRM_A}
