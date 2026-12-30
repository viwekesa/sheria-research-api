"""Case search and viewer endpoints, backed by the per-firm database corpus."""

from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import quote

import pytest
from kenya_case_research.courts import authority_for
from kenya_case_research.testing import response, text, tool_use
from sqlalchemy import Engine
from sqlalchemy import text as sql
from structlog.testing import capture_logs

from tests.conftest import FIRM_A, FIRM_B, USER_B, RunEnv, auth
from tests.corpus_helpers import CITE_B_ONLY, Corpus, build_corpus
from tests.helpers import CITE_A, CITE_B, QUOTE_A, RUNS, create_and_send

CASES = "/api/v1/cases"


def url(citation: str, suffix: str = "") -> str:
    return f"{CASES}/{quote(citation, safe='')}{suffix}"


@pytest.fixture
def corpus(db: Engine, tmp_path: Path) -> Corpus:
    return build_corpus(db, tmp_path)


@pytest.fixture
def env(make_env: Callable[..., RunEnv], corpus: Corpus) -> Iterator[RunEnv]:
    yield make_env(source_for=corpus.source_for)


def test_search_returns_ranked_summaries_with_court_weight(env: RunEnv) -> None:
    r = env.client.get(CASES, params={"query": "director personally liable veil"}, headers=auth())
    assert r.status_code == 200
    body = r.json()
    top = body["items"][0]
    assert (top["court"], top["weight"]) == authority_for("KECA")
    assert top["citation"] == CITE_A
    assert top["year"] == 2021 and top["relevance_score"] > 0 and "director" in top["snippet"]
    scores = [i["relevance_score"] for i in body["items"]]
    assert scores == sorted(scores, reverse=True) and body["next_cursor"] is None


def test_search_pages_with_cursor(env: RunEnv) -> None:
    first = env.client.get(CASES, params={"query": "company", "limit": 1}, headers=auth()).json()
    assert len(first["items"]) == 1 and first["next_cursor"]
    second = env.client.get(
        CASES, params={"query": "company", "limit": 1, "cursor": first["next_cursor"]},
        headers=auth(),
    ).json()  # fmt: skip
    assert len(second["items"]) == 1 and second["next_cursor"] is None
    assert {first["items"][0]["citation"], second["items"][0]["citation"]} == {CITE_A, CITE_B}


def test_browse_without_a_query_lists_newest_first(env: RunEnv) -> None:
    body = env.client.get(CASES, headers=auth()).json()
    assert [i["citation"] for i in body["items"]] == [CITE_A, CITE_B]  # 2021 before 2019
    assert all(i["snippet"] is None and i["relevance_score"] is None for i in body["items"])
    p1 = env.client.get(CASES, params={"limit": 1}, headers=auth()).json()
    p2 = env.client.get(
        CASES, params={"limit": 1, "cursor": p1["next_cursor"]}, headers=auth()
    ).json()
    assert [p1["items"][0]["citation"], p2["items"][0]["citation"]] == [CITE_A, CITE_B]
    assert p2["next_cursor"] is None


def test_filters_by_court_and_year(env: RunEnv) -> None:
    def cites(**params: object) -> list[str]:
        r = env.client.get(CASES, params=params, headers=auth())
        assert r.status_code == 200, r.text
        return [i["citation"] for i in r.json()["items"]]

    assert cites(court="keca") == [CITE_A]  # case-insensitive
    assert cites(query="company", court="KEHC") == [CITE_B]
    assert cites(year_from=2020) == [CITE_A]
    assert cites(year_to=2019) == [CITE_B]
    assert cites(query="company", year_from=2022) == []
    assert cites(court="KESC") == []


def test_bad_parameters_and_cursors_are_422(env: RunEnv) -> None:
    for params in ({"limit": 0}, {"limit": 51}, {"court": "K*"}, {"year_from": 12}):
        assert env.client.get(CASES, params=params, headers=auth()).status_code == 422, params
    search = env.client.get(CASES, params={"query": "company", "limit": 1}, headers=auth()).json()
    browse = env.client.get(CASES, params={"limit": 1}, headers=auth()).json()
    for params in (
        {"cursor": "not-base64!!"},
        {"cursor": browse["next_cursor"], "query": "company"},  # browse cursor on a search
        {"cursor": search["next_cursor"]},  # search cursor on a browse list
    ):
        r = env.client.get(CASES, params=params, headers=auth())
        assert r.status_code == 422 and r.json()["type"] == "request.invalid_cursor", params


def test_read_a_judgment(env: RunEnv) -> None:
    for form in (CITE_A, "[2021] KECA 100"):
        r = env.client.get(url(form), headers=auth())
        assert r.status_code == 200, form
        body = r.json()
        assert body["citation"] == CITE_A and body["year"] == 2021
        assert (body["court"], body["weight"]) == authority_for("KECA")
        assert QUOTE_A in body["text"]


def test_unknown_citation_is_404(env: RunEnv) -> None:
    for bad in ("[1999] KEHC 1 (KLR)", "not a citation", CITE_B_ONLY):  # last: other firm's
        r = env.client.get(url(bad), headers=auth())
        assert r.status_code == 404 and r.json()["type"] == "case.not_found", bad


def test_quote_in_context(env: RunEnv) -> None:
    r = env.client.get(url(CITE_A, "/context"), params={"quote": QUOTE_A.upper()}, headers=auth())
    assert r.status_code == 200
    body = r.json()
    assert body["match"] == QUOTE_A  # the judgment's own wording, not the caller's casing
    assert body["before"].endswith("Citation: [2021] KECA 100 (KLR)\n")
    assert body["after"].startswith(" unless the corporate veil")


def test_quote_not_in_the_judgment_is_404_without_echo(env: RunEnv) -> None:
    secret = "a director is always liable SENTINEL-NOT-THERE"
    r = env.client.get(url(CITE_A, "/context"), params={"quote": secret}, headers=auth())
    assert r.status_code == 404 and r.json()["type"] == "quote.not_found"
    assert "SENTINEL-NOT-THERE" not in r.text
    short = env.client.get(url(CITE_A, "/context"), params={"quote": "too short"}, headers=auth())
    assert short.status_code == 422
    other = env.client.get(url(CITE_B_ONLY, "/context"), params={"quote": QUOTE_A}, headers=auth())
    assert other.status_code == 404 and other.json()["type"] == "case.not_found"


def test_roles(env: RunEnv) -> None:
    assert env.client.get(CASES).status_code == 401
    assert env.client.get(CASES, headers=auth(role="compliance")).status_code == 403
    assert env.client.get(CASES, headers=auth(role="admin")).status_code == 200
    assert env.client.get(url(CITE_A), headers=auth(role="compliance")).status_code == 403


def test_search_text_is_never_logged(env: RunEnv) -> None:
    with capture_logs() as logs:
        env.client.get(CASES, params={"query": "SENTINEL-CLIENT-NAME"}, headers=auth())
        env.client.get(
            url(CITE_A, "/context"), params={"quote": "SENTINEL-CLIENT-QUOTE xxxxxxxxxxx"},
            headers=auth(),
        )  # fmt: skip
    assert logs and "SENTINEL" not in str(logs)


def test_engine_and_endpoints_use_the_same_firm_source(
    make_env: Callable[..., RunEnv], corpus: Corpus
) -> None:
    script = [
        response("tool_use", tool_use("r", "read_case", citation=CITE_A)),
        response("end_turn", text("done")),
    ]
    env = make_env(script, source_for=corpus.source_for)
    run_a = create_and_send(env)
    assert env.client.get(f"{RUNS}/{run_a}", headers=auth()).json()["status"] == "completed"
    assert env.client.get(CASES, headers=auth()).status_code == 200
    assert set(corpus.asked) == {FIRM_A}  # run and endpoint both went through the firm's source

    # Firm B's run cannot read firm A's judgment: the tool answers "not found".
    env_b = make_env(list(script), source_for=corpus.source_for)
    r = env_b.client.post(RUNS, json={"question": "q"}, headers=auth(firm=FIRM_B, user=USER_B))
    run_b = r.json()["id"]
    env_b.client.post(
        f"{RUNS}/{run_b}/outbound",
        json={"decision": "send"},
        headers=auth(firm=FIRM_B, user=USER_B),
    )
    with env_b.engine.connect() as c:
        state = c.execute(
            sql("select state::text from runs where id = :i"), {"i": run_b}
        ).scalar_one()
    assert "Not found" in state and QUOTE_A not in state
    assert set(corpus.asked) == {FIRM_A, FIRM_B}
