"""The per-firm corpus: judgment store safety, ingest primitive, cache and tenancy."""

import hashlib
import uuid
from pathlib import Path

import pytest
from kenya_case_research.ports import SystemClock
from sqlalchemy import Engine
from sqlalchemy import text as sql

from app.services.corpus import LocalJudgmentStore, StoreError, store_case
from tests.conftest import FIRM_A, FIRM_B, USER_A
from tests.corpus_helpers import CITE_B_ONLY, FIRM_B_CASE, build_corpus
from tests.helpers import CITE_A, CITE_B


def test_store_round_trips_text(tmp_path: Path) -> None:
    store = LocalJudgmentStore(tmp_path)
    uri = store.put(FIRM_A, "judgment text \u2019 with unicode")
    assert store.get(FIRM_A, uri) == "judgment text \u2019 with unicode"
    assert uri.startswith(f"local:{FIRM_A}/")


def test_store_rejects_other_firms_and_hostile_uris(tmp_path: Path) -> None:
    store = LocalJudgmentStore(tmp_path)
    uri = store.put(FIRM_A, "text")
    with pytest.raises(StoreError):
        store.get(FIRM_B, uri)  # a uri of firm A's is refused for firm B
    name = uri.split("/")[-1]
    for bad in (
        "local:../../etc/passwd",
        f"local:{FIRM_A}/../{name}",
        f"local:{FIRM_A}/{name}/../x.txt",
        "/etc/passwd",
        f"local:{FIRM_A}/{'0' * 32}.txt",  # well-formed but missing
        "",
    ):
        with pytest.raises(StoreError):
            store.get(FIRM_A, bad)


def test_store_filenames_are_content_hashes(tmp_path: Path) -> None:
    store = LocalJudgmentStore(tmp_path)
    uri = store.put(FIRM_A, "../../escape")
    assert store.put(FIRM_A, "../../escape") == uri  # idempotent: same text, same file
    assert store.put(FIRM_A, "other text") != uri  # a different text never replaces it
    assert store.get(FIRM_A, uri) == "../../escape"
    assert len(list((tmp_path / str(FIRM_A)).glob("*.txt"))) == 2
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert all(p.parent == tmp_path / str(FIRM_A) for p in files)
    assert uri.split("/")[-1] in {p.name for p in files}
    assert not list(tmp_path.glob("*.tmp")) and not list((tmp_path / str(FIRM_A)).glob("*.tmp"))


def test_store_case_records_metadata_and_skips_duplicates(db: Engine, tmp_path: Path) -> None:
    corpus = build_corpus(db, tmp_path)
    assert corpus.add(FIRM_A, USER_A, FIRM_B_CASE) is True  # new for firm A
    assert corpus.add(FIRM_A, USER_A, FIRM_B_CASE) is False  # duplicate within a firm
    with db.connect() as c:
        row = c.execute(
            sql("select * from cases where firm_id = :f and case_key = '[2022] KEHC 900'"),
            {"f": FIRM_A},
        ).one()
    assert row.text_sha256 == hashlib.sha256(FIRM_B_CASE.text.encode()).hexdigest()
    assert row.char_count == len(FIRM_B_CASE.text) and row.ingested_by == USER_A
    assert len(list((tmp_path / "judgments" / str(FIRM_A)).glob("*.txt"))) == 3


def test_firms_see_only_their_own_judgments(db: Engine, tmp_path: Path) -> None:
    corpus = build_corpus(db, tmp_path)
    a, b = corpus.catalog.source_for(FIRM_A), corpus.catalog.source_for(FIRM_B)
    assert a.get(CITE_A) is not None and b.get(CITE_A) is None
    assert b.get(CITE_B_ONLY) is not None and a.get(CITE_B_ONLY) is None
    assert [h["citation"] for h in b.search("company", None, None, None, 10)] == [CITE_B_ONLY]
    assert CITE_B_ONLY not in str(a.search("company seal partnership", None, None, None, 10))


def test_new_judgments_are_visible_without_a_restart(db: Engine, tmp_path: Path) -> None:
    corpus = build_corpus(db, tmp_path)
    source = corpus.catalog.source_for(FIRM_A)
    assert source.get(CITE_B_ONLY) is None  # warms the cache
    assert corpus.add(FIRM_A, USER_A, FIRM_B_CASE)
    assert source.get(CITE_B_ONLY) is not None  # same source object, fingerprint changed


def test_cache_avoids_rereading_unchanged_judgments(db: Engine, tmp_path: Path) -> None:
    corpus = build_corpus(db, tmp_path)
    source = corpus.catalog.source_for(FIRM_A)
    source.get(CITE_A)
    for f in (tmp_path / "judgments" / str(FIRM_A)).glob("*.txt"):
        f.unlink()  # if the next read hit the disk, the case would vanish
    assert source.get(CITE_A) is not None


def test_a_judgment_whose_text_is_missing_is_not_offered(db: Engine, tmp_path: Path) -> None:
    corpus = build_corpus(db, tmp_path)
    with db.connect() as c:
        uri = c.execute(
            sql("select storage_uri from cases where firm_id=:f and case_key='[2021] KECA 100'"),
            {"f": FIRM_A},
        ).scalar_one()
    (tmp_path / "judgments" / str(FIRM_A) / uri.split("/")[-1]).unlink()
    source = corpus.catalog.source_for(FIRM_A)  # fail closed: skip it, serve the rest
    assert source.get(CITE_A) is None
    assert source.get(CITE_B) is not None


def test_storage_uri_pointing_at_another_firm_is_refused(db: Engine, tmp_path: Path) -> None:
    corpus = build_corpus(db, tmp_path)
    with db.begin() as c:  # a tampered row: firm A's metadata pointing at firm B's file
        b_uri = c.execute(sql("select storage_uri from cases where firm_id=:f"), {"f": FIRM_B})
        c.execute(
            sql("update cases set storage_uri=:u where firm_id=:f and case_key='[2021] KECA 100'"),
            {"u": b_uri.scalar_one(), "f": FIRM_A},
        )
    assert corpus.catalog.source_for(FIRM_A).get(CITE_A) is None


def test_store_case_needs_a_provisioned_firm(db: Engine, tmp_path: Path) -> None:
    corpus = build_corpus(db, tmp_path)
    with corpus.sessions() as s, pytest.raises(Exception):  # noqa: B017  (FK violation)
        store_case(s, corpus.store, SystemClock(), uuid.uuid4(), FIRM_B_CASE, ingested_by=None)
        s.commit()


def test_case_repo_filters_every_query_by_firm(db: Engine, tmp_path: Path) -> None:
    """The repo is the first layer of tenancy; the store's firm check is the second."""
    from app.db.cases import CaseRepo

    corpus = build_corpus(db, tmp_path)
    with corpus.sessions() as s:
        a, b = CaseRepo(s, FIRM_A), CaseRepo(s, FIRM_B)
        assert {r.case_key for r in a.all()} == {"[2021] KECA 100", "[2019] KEHC 555"}
        assert {r.case_key for r in b.all()} == {"[2022] KEHC 900"}
        assert a.fingerprint()[0] == 2 and b.fingerprint()[0] == 1
        assert a.exists("[2022] KEHC 900") is False and b.exists("[2022] KEHC 900") is True
        kw = {"court_code": None, "year_from": None, "year_to": None, "limit": 10, "after": None}
        assert {r.case_key for r in b.browse(**kw)} == {"[2022] KEHC 900"}
