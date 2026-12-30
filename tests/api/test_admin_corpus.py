"""Admin ingest: the only way judgments enter the service."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID

import pytest
from sqlalchemy import Engine
from sqlalchemy import text as sql

from app.services.corpus import LocalJudgmentStore
from tests.conftest import FIRM_A, FIRM_B, USER_A, USER_B, RunEnv, auth
from tests.corpus_helpers import Corpus

CORPUS = "/api/v1/admin/corpus"
CASES = "/api/v1/cases"
ADMIN = {"role": "admin"}
ADMIN_B = {"role": "admin", "firm": FIRM_B, "user": USER_B}


def judgment(cite: str, title: str = "Alpha v Beta (SYNTHETIC)", body: str = "") -> bytes:
    return (
        f"{title}\nSYNTHETIC TEST DATA - NOT A REAL JUDGMENT\n{cite}\n"
        f"A synthetic holding about estoppel. {body}"
    ).encode()


def upload(env: RunEnv, files: list[tuple[str, bytes]], **who: Any) -> Any:
    return env.client.post(
        CORPUS,
        files=[("files", (name, data, "text/plain")) for name, data in files],
        headers=auth(**(who or ADMIN)),
    )


@pytest.fixture
def corpus(db: Engine, tmp_path: Path) -> Corpus:
    from app.db.session import make_session_factory
    from app.services.corpus import CorpusCatalog

    sessions = make_session_factory(db)
    store = LocalJudgmentStore(tmp_path / "judgments")
    return Corpus(sessions, store, CorpusCatalog(sessions, store), [])


@pytest.fixture
def env(make_env: Callable[..., RunEnv], corpus: Corpus) -> RunEnv:
    return make_env(source_for=corpus.source_for, judgment_store=corpus.store)


def results(r: Any) -> dict[str, dict[str, Any]]:
    assert r.status_code == 200, r.text
    return {x["filename"]: x for x in r.json()["results"]}


def test_ingest_reports_each_file_and_makes_judgments_searchable(env: RunEnv) -> None:
    r = upload(
        env,
        [
            ("one.txt", judgment("[2020] KEHC 321 (KLR)")),
            ("two.txt", judgment("[2018] KECA 77 (KLR)", title="Gamma v Delta (SYNTHETIC)")),
            ("none.txt", b"A judgment with no neutral citation at all."),
        ],
    )
    got = results(r)
    assert got["one.txt"]["status"] == "ingested" and got["one.txt"]["citation"].endswith("(KLR)")
    assert got["two.txt"]["citation"] == "[2018] KECA 77 (KLR)"
    assert (
        got["none.txt"]["status"] == "skipped_no_citation" and got["none.txt"]["citation"] is None
    )
    assert r.json()["counts"] == {"ingested": 2, "skipped_no_citation": 1}
    # An advocate of the same firm can now find and read them, with no restart.
    hit = env.client.get(CASES, params={"query": "estoppel"}, headers=auth()).json()["items"]
    assert {h["citation"] for h in hit} == {"[2020] KEHC 321 (KLR)", "[2018] KECA 77 (KLR)"}
    read = env.client.get(f"{CASES}/{quote('[2018] KECA 77', safe='')}", headers=auth())
    assert read.status_code == 200 and "estoppel" in read.json()["text"]


def test_duplicates_are_reported_and_never_replace_the_original(env: RunEnv) -> None:
    cite = "[2020] KEHC 321 (KLR)"
    first = judgment(cite, body="ORIGINAL TEXT")
    assert results(upload(env, [("a.txt", first)]))["a.txt"]["status"] == "ingested"
    again = results(
        upload(env, [("b.txt", first), ("c.txt", judgment(cite, body="REPLACEMENT TEXT"))])
    )
    assert again["b.txt"]["status"] == again["c.txt"]["status"] == "duplicate"
    text = env.client.get(f"{CASES}/{quote(cite, safe='')}", headers=auth()).json()["text"]
    assert "ORIGINAL TEXT" in text and "REPLACEMENT" not in text


def test_the_same_judgment_twice_in_one_upload(env: RunEnv) -> None:
    f = judgment("[2020] KEHC 321 (KLR)")
    r = upload(env, [("x.txt", f), ("y.txt", f)])
    assert [x["status"] for x in r.json()["results"]] == ["ingested", "duplicate"]


def test_concurrent_uploads_of_one_judgment_ingest_it_once(env: RunEnv) -> None:
    f = judgment("[2020] KEHC 321 (KLR)")

    def go(_: int) -> str:
        return str(upload(env, [("c.txt", f)]).json()["results"][0]["status"])

    with ThreadPoolExecutor(4) as pool:
        statuses = list(pool.map(go, range(4)))
    assert sorted(statuses) == ["duplicate"] * 3 + ["ingested"]


def test_rejected_files_say_why_and_do_not_block_the_rest(
    make_env: Callable[..., RunEnv], corpus: Corpus
) -> None:
    env = make_env(source_for=corpus.source_for, judgment_store=corpus.store, max_upload_bytes=400)
    got = results(
        upload(
            env,
            [
                ("notes.pdf", b"%PDF"),
                ("big.txt", judgment("[2020] KEHC 1 (KLR)", body="x" * 500)),
                ("latin.txt", b"caf\xe9 [2020] KEHC 2 (KLR)"),
                ("nul.txt", b"[2020] KEHC 3 (KLR)\x00binary"),
                ("empty.txt", b""),
                ("good.txt", judgment("[2020] KEHC 4 (KLR)")),
            ],
        )
    )
    assert {n: (g["status"], g["reason"]) for n, g in got.items()} == {
        "notes.pdf": ("rejected", "not_txt"),
        "big.txt": ("rejected", "too_large"),
        "latin.txt": ("rejected", "not_utf8"),
        "nul.txt": ("rejected", "not_text"),
        "empty.txt": ("skipped_no_citation", None),
        "good.txt": ("ingested", None),
    }


def test_a_byte_order_mark_is_ignored(env: RunEnv) -> None:
    r = upload(env, [("bom.txt", b"\xef\xbb\xbf" + judgment("[2020] KEHC 9 (KLR)"))])
    assert results(r)["bom.txt"]["status"] == "ingested"
    title = env.client.get(CASES, headers=auth()).json()["items"][0]["title"]
    assert title == "Alpha v Beta (SYNTHETIC)"  # no stray BOM character


def test_filenames_cannot_escape_or_leak_directories(env: RunEnv, tmp_path: Path) -> None:
    r = upload(env, [("../../etc/evil.txt", judgment("[2020] KEHC 5 (KLR)"))])
    assert list(results(r)) == ["evil.txt"]
    written = {p for p in tmp_path.rglob("*") if p.is_file()}
    assert written and all((tmp_path / "judgments") in p.parents for p in written)


def test_unrecognised_court_codes_load_with_a_warning(env: RunEnv) -> None:
    r = upload(env, [("odd.txt", judgment("[2020] KEZZ 5 (KLR)"))])
    assert results(r)["odd.txt"]["warnings"] == ["unrecognised_court_code"]
    item = env.client.get(CASES, headers=auth()).json()["items"][0]
    assert item["weight"] == "Check status manually."  # fails closed to "check manually"


def test_a_storage_failure_rejects_that_file_only(
    make_env: Callable[..., RunEnv], corpus: Corpus
) -> None:
    class Flaky(LocalJudgmentStore):
        def put(self, firm_id: UUID, text: str) -> str:
            if "FAIL-ME" in text:
                raise OSError("disk full")
            return super().put(firm_id, text)

    store = Flaky(corpus.store._root)
    env = make_env(source_for=corpus.source_for, judgment_store=store)
    got = results(
        upload(
            env,
            [
                ("bad.txt", judgment("[2020] KEHC 6 (KLR)", body="FAIL-ME")),
                ("ok.txt", judgment("[2020] KEHC 7 (KLR)")),
            ],
        )
    )
    assert (got["bad.txt"]["status"], got["bad.txt"]["reason"]) == ("rejected", "storage_error")
    assert got["ok.txt"]["status"] == "ingested"


def test_upload_limits_and_malformed_requests(
    make_env: Callable[..., RunEnv], corpus: Corpus
) -> None:
    env = make_env(source_for=corpus.source_for, judgment_store=corpus.store, max_upload_files=2)
    three = [(f"{i}.txt", judgment(f"[2020] KEHC {i} (KLR)")) for i in range(3)]
    r = upload(env, three)
    assert r.status_code == 422 and r.json()["type"] == "upload.too_many_files"
    assert env.client.get(CASES, headers=auth()).json()["items"] == []  # nothing was ingested
    assert env.client.post(CORPUS, headers=auth(**ADMIN)).status_code == 422  # no files at all


def test_only_admins_may_upload_or_see_stats(env: RunEnv) -> None:
    files = [("a.txt", judgment("[2020] KEHC 1 (KLR)"))]
    for role in ("advocate", "compliance"):
        assert upload(env, files, role=role).status_code == 403
        assert env.client.get(f"{CORPUS}/stats", headers=auth(role=role)).status_code == 403
    assert env.client.post(CORPUS, files=[("files", ("a.txt", b"x"))]).status_code == 401
    assert env.client.get(f"{CORPUS}/stats").status_code == 401
    assert env.client.get(CASES, headers=auth()).json()["items"] == []  # nothing got in


def test_ingest_is_audited_with_who_and_what(env: RunEnv) -> None:
    upload(
        env,
        [
            ("ok.txt", judgment("[2020] KEHC 1 (KLR)")),
            ("none.txt", b"no citation here"),
            ("x.pdf", b"x"),
        ],
    )
    with env.engine.connect() as c:
        rows = c.execute(
            sql(
                "select event, actor_id, actor_type, run_id, firm_id, detail "
                "from audit_events order by id"
            )
        ).all()
    assert [r.event for r in rows] == ["case_ingested", "case_skipped", "case_skipped"]
    assert all(
        r.actor_id == USER_A and r.actor_type == "user" and r.firm_id == FIRM_A for r in rows
    )
    assert rows[0].detail == {
        "citation": "[2020] KEHC 1 (KLR)",
        "filename": "ok.txt",
        "chars": rows[0].detail["chars"],
    }
    assert [r.detail["reason"] for r in rows[1:]] == ["no_neutral_citation", "not_txt"]


def test_a_fresh_firms_first_request_can_be_an_upload(env: RunEnv) -> None:
    """Nothing has provisioned firm B yet; the upload must still work (and be B's alone)."""
    r = upload(env, [("a.txt", judgment("[2020] KEHC 1 (KLR)"))], **ADMIN_B)
    assert results(r)["a.txt"]["status"] == "ingested"
    with env.engine.connect() as c:
        owners = c.execute(sql("select firm_id, ingested_by from cases")).all()
    assert owners == [(FIRM_B, USER_B)]


def test_stats_count_by_court_and_year_and_list_skipped_files(env: RunEnv) -> None:
    upload(
        env,
        [
            ("a.txt", judgment("[2020] KEHC 1 (KLR)")),
            ("b.txt", judgment("[2020] KEHC 2 (KLR)")),
            ("c.txt", judgment("[2018] KECA 3 (KLR)")),
            ("d.txt", judgment("[2018] KEZZ 4 (KLR)")),
            ("skip.txt", b"nothing citable"),
            ("img.png", b"\x89PNG"),
        ],
    )
    stats = env.client.get(f"{CORPUS}/stats", headers=auth(**ADMIN)).json()
    assert stats["total"] == 4
    courts = {c["court_code"]: (c["court"], c["count"]) for c in stats["by_court"]}
    assert courts["KEHC"] == ("High Court", 2) and courts["KECA"] == ("Court of Appeal", 1)
    assert courts["KEZZ"][1] == 1
    assert stats["by_year"] == [{"year": 2020, "count": 2}, {"year": 2018, "count": 2}]
    skipped = {s["filename"]: s["reason"] for s in stats["recent_skipped"]}
    assert skipped == {"skip.txt": "no_neutral_citation", "img.png": "not_txt"}
    assert stats["recent_skipped"][0]["at"].startswith("2026-01-01")  # the injected clock


def test_stats_on_an_empty_corpus(env: RunEnv) -> None:
    stats = env.client.get(f"{CORPUS}/stats", headers=auth(**ADMIN)).json()
    assert stats == {"total": 0, "by_court": [], "by_year": [], "recent_skipped": []}
