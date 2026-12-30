"""A database-backed corpus with synthetic judgments for two firms."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from kenya_case_research import LocalCorpus
from kenya_case_research.ports import SystemClock
from kenya_case_research.sources import Case, CaseSource
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.runs import ensure_principal
from app.db.session import make_session_factory
from app.services.corpus import CorpusCatalog, LocalJudgmentStore, store_case
from tests.conftest import CORPUS_DIR, FIRM_A, FIRM_B, USER_A, USER_B

CITE_B_ONLY = "[2022] KEHC 900 (KLR)"
FIRM_B_CASE = Case(
    key="[2022] KEHC 900",
    citation=CITE_B_ONLY,
    title="Beta Traders v Gamma Ltd (SYNTHETIC)",
    court_code="KEHC",
    year=2022,
    text=(
        "SYNTHETIC TEST DATA - NOT A REAL JUDGMENT\n[2022] KEHC 900 (KLR)\n"
        "A firm-B-only holding about partnership dissolution and the company seal."
    ),
)


@dataclass
class Corpus:
    sessions: "sessionmaker[Session]"
    store: LocalJudgmentStore
    catalog: CorpusCatalog
    asked: list[UUID]  # firms the engine / endpoints asked a source for

    def source_for(self, firm_id: UUID) -> CaseSource:
        self.asked.append(firm_id)
        return self.catalog.source_for(firm_id)

    def add(self, firm: UUID, user: UUID, case: Case) -> bool:
        with self.sessions() as s:
            ensure_principal(
                s, firm_id=firm, firm_name="Synthetic & Co", user_id=user,
                user_name="Test", role="admin",
            )  # fmt: skip
            added = store_case(s, self.store, SystemClock(), firm, case, ingested_by=user)
            s.commit()
        return added


def build_corpus(db: Engine, root: Path) -> Corpus:
    sessions = make_session_factory(db)
    store = LocalJudgmentStore(root / "judgments")
    corpus = Corpus(sessions, store, CorpusCatalog(sessions, store), [])
    for case in LocalCorpus(CORPUS_DIR, verbose=False).by_key.values():
        corpus.add(FIRM_A, USER_A, case)
    corpus.add(FIRM_B, USER_B, FIRM_B_CASE)
    return corpus


SourceFor = Callable[[UUID], CaseSource]
