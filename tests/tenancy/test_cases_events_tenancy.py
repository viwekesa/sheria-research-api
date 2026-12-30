"""Rule 5 for the case and event endpoints: the firm comes from the token, never the request."""

from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import Engine

from tests.conftest import FIRM_A, FIRM_B, USER_B, RunEnv, auth
from tests.corpus_helpers import CITE_B_ONLY, build_corpus
from tests.helpers import CITE_A, CITE_B, QUOTE_A, RUNS, awaiting_run, sse, two_authority_script

CASES = "/api/v1/cases"
B = {"firm": FIRM_B, "user": USER_B}


def path(citation: str, suffix: str = "") -> str:
    return f"{CASES}/{quote(citation, safe='')}{suffix}"


def test_each_firm_searches_and_browses_only_its_own_corpus(
    make_env: Callable[..., RunEnv], db: Engine, tmp_path: Path
) -> None:
    env = make_env(source_for=build_corpus(db, tmp_path).source_for)

    def cites(params: dict[str, str], who: dict[str, object]) -> list[str]:
        r = env.client.get(CASES, params=params, headers=auth(**who))
        assert r.status_code == 200
        return [i["citation"] for i in r.json()["items"]]

    assert set(cites({"query": "company"}, {})) == {CITE_A, CITE_B}
    assert cites({"query": "company"}, B) == [CITE_B_ONLY]
    assert cites({}, B) == [CITE_B_ONLY]
    assert cites({"query": "director personally liable veil"}, B) == []
    # A firm id in the request is ignored: the token decides.
    assert cites({"firm_id": str(FIRM_A)}, B) == [CITE_B_ONLY]
    assert set(cites({"firm_id": str(FIRM_B)}, {})) == {CITE_A, CITE_B}


def test_other_firms_judgments_cannot_be_read_or_quoted(
    make_env: Callable[..., RunEnv], db: Engine, tmp_path: Path
) -> None:
    env = make_env(source_for=build_corpus(db, tmp_path).source_for)
    assert env.client.get(path(CITE_A), headers=auth(**B)).status_code == 404
    ctx = env.client.get(path(CITE_A, "/context"), params={"quote": QUOTE_A}, headers=auth(**B))
    assert ctx.status_code == 404 and ctx.json()["type"] == "case.not_found"
    same = env.client.get(path("[1999] KEHC 1 (KLR)"), headers=auth(**B))
    assert same.json()["type"] == "case.not_found"  # indistinguishable from "does not exist"
    assert env.client.get(path(CITE_B_ONLY), headers=auth()).status_code == 404


def test_other_firms_cannot_follow_a_run(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    assert sse(env, run_id)  # the owner can
    for last in (None, "0", "999999"):
        headers = {**auth(**B), **({"Last-Event-ID": last} if last else {})}
        r = env.client.get(f"{RUNS}/{run_id}/events", headers=headers)
        assert r.status_code == 404 and r.json()["type"] == "run.not_found", last
        assert "approval" not in r.text and "awaiting" not in r.text


def test_a_firms_stream_never_includes_another_firms_events(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env(two_authority_script())
    run_a, _ = awaiting_run(env)
    r = env.client.post(RUNS, json={"question": "firm b"}, headers=auth(**B))
    run_b = r.json()["id"]
    stream_b = sse(env, run_b, **B)
    assert [e["event"] for e in stream_b] == ["run.status"]
    assert run_a not in str(stream_b)
