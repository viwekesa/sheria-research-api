"""Cross-tenant checks: another firm, or another user in the same firm, gets 404 and no data."""

from collections.abc import Callable

import pytest
from kenya_case_research.testing import response, text

from tests.conftest import FIRM_B, USER_A2, USER_B, RunEnv, auth

RUNS = "/api/v1/runs"
RAW = "Director liability, ID 12345678"

OTHER_PRINCIPALS = {
    "other_firm": lambda: auth(firm=FIRM_B, user=USER_B),
    "colleague_same_firm": lambda: auth(user=USER_A2),
}


@pytest.fixture
def owned(make_env: Callable[..., RunEnv]) -> tuple[RunEnv, str]:
    env = make_env([response("end_turn", text("done"))])
    r = env.client.post(RUNS, json={"question": RAW}, headers=auth())
    return env, r.json()["id"]


@pytest.mark.parametrize("who", OTHER_PRINCIPALS)
def test_cannot_read_anothers_run(owned: tuple[RunEnv, str], who: str) -> None:
    env, run_id = owned
    r = env.client.get(f"{RUNS}/{run_id}", headers=OTHER_PRINCIPALS[who]())
    assert r.status_code == 404 and r.json()["type"] == "run.not_found"
    assert "[ID_NUMBER]" not in r.text


@pytest.mark.parametrize("who", OTHER_PRINCIPALS)
@pytest.mark.parametrize("body", [{"decision": "send"}, {"decision": "cancel"}])
def test_cannot_decide_anothers_outbound(
    owned: tuple[RunEnv, str], who: str, body: dict[str, str]
) -> None:
    env, run_id = owned
    r = env.client.post(f"{RUNS}/{run_id}/outbound", json=body, headers=OTHER_PRINCIPALS[who]())
    assert r.status_code == 404
    assert env.model.calls == []  # a foreign send must never reach the model
    mine = env.client.get(f"{RUNS}/{run_id}", headers=auth()).json()
    assert mine["status"] == "awaiting_outbound_approval"


@pytest.mark.parametrize("who", OTHER_PRINCIPALS)
def test_cannot_cancel_anothers_run(owned: tuple[RunEnv, str], who: str) -> None:
    env, run_id = owned
    r = env.client.post(f"{RUNS}/{run_id}/cancel", headers=OTHER_PRINCIPALS[who]())
    assert r.status_code == 404
    assert env.client.get(f"{RUNS}/{run_id}", headers=auth()).json()["status"] != "cancelled"


@pytest.mark.parametrize("who", OTHER_PRINCIPALS)
def test_lists_never_include_anothers_runs(owned: tuple[RunEnv, str], who: str) -> None:
    env, _ = owned
    r = env.client.get(RUNS, headers=OTHER_PRINCIPALS[who]())
    assert r.status_code == 200 and r.json() == {"items": [], "next_cursor": None}


def test_idempotency_keys_do_not_cross_firms(owned: tuple[RunEnv, str]) -> None:
    env, run_id = owned
    key = {"Idempotency-Key": "shared-key"}
    mine = env.client.post(
        f"{RUNS}/{run_id}/outbound", json={"decision": "cancel"}, headers={**auth(), **key}
    )
    theirs = env.client.post(
        f"{RUNS}/{run_id}/outbound",
        json={"decision": "cancel"},
        headers={**auth(firm=FIRM_B, user=USER_B), **key},
    )
    assert mine.status_code == 200
    assert theirs.status_code == 404  # no replay of someone else's stored response


def test_run_cursor_cannot_reach_another_tenants_rows(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    mine = env.client.post(RUNS, json={"question": "mine"}, headers=auth()).json()
    theirs = env.client.post(
        RUNS, json={"question": "theirs"}, headers=auth(firm=FIRM_B, user=USER_B)
    )
    page = env.client.get(f"{RUNS}?limit=1", headers=auth()).json()
    assert [r["id"] for r in page["items"]] == [mine["id"]]
    assert theirs.json()["id"] not in str(page)


def test_user_id_bound_to_another_firm_is_refused(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    assert env.client.get(RUNS, headers=auth()).status_code == 200  # provisions USER_A in FIRM_A
    r = env.client.get(RUNS, headers=auth(firm=FIRM_B))  # same user id, different firm
    assert r.status_code == 403
