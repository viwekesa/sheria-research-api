"""Per-firm case sources.

The firm's judgments are metadata rows (`cases`) plus text behind a `JudgmentStore`. The
engine and the `/cases` endpoints use the same `CaseSource` for a firm, so there is one search
path. Nothing here fetches from the internet: judgments arrive only through ingest, from files
the firm lawfully holds."""

import hashlib
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from kenya_case_research.logs import get_logger
from kenya_case_research.ports import Clock
from kenya_case_research.sources import Case, CaseSource, InMemoryCorpus
from sqlalchemy.orm import Session, sessionmaker

from app.db.cases import CaseRepo
from app.db.models import CaseRecord

log = get_logger(__name__)
_URI_RE = re.compile(
    r"^local:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([0-9a-f]{32})\.txt$"
)


class StoreError(Exception):
    """The judgment text could not be stored or read."""


class JudgmentStore(Protocol):
    """Where judgment text lives. Local disk for dev; an S3-compatible store later."""

    def put(self, firm_id: uuid.UUID, text: str) -> str:
        """Store the text and return its `storage_uri`. Content-addressed: the same text always
        gives the same uri and a different text can never replace it."""
        ...

    def get(self, firm_id: uuid.UUID, storage_uri: str) -> str:
        """Read the text. Refuses a uri that belongs to another firm."""
        ...


class LocalJudgmentStore:
    """Files under `<root>/<firm_id>/<hash of the text>.txt`. The name is a hash, so nothing a
    caller supplies can influence the path, and repeated or concurrent writes of one judgment
    are harmless."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def put(self, firm_id: uuid.UUID, text: str) -> str:
        name = hashlib.sha256(text.encode()).hexdigest()[:32]
        folder = self._root / str(firm_id)
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, folder / f"{name}.txt")  # atomic: readers never see half a file
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return f"local:{firm_id}/{name}.txt"

    def get(self, firm_id: uuid.UUID, storage_uri: str) -> str:
        m = _URI_RE.match(storage_uri)
        if m is None or m.group(1) != str(firm_id):  # fail closed, including cross-firm uris
            raise StoreError("invalid storage uri")
        path = self._root / m.group(1) / f"{m.group(2)}.txt"
        try:
            return path.read_text(encoding="utf-8")
        except OSError as e:
            raise StoreError("judgment text unavailable") from e


class EmptyCorpus:
    """Fail closed: no judgments are searchable or readable (no database configured)."""

    def search(
        self,
        query: str,
        court: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        return []

    def get(self, citation: str) -> Case | None:
        return None


class CorpusCatalog:
    """Builds each firm's `CaseSource` from the database and the judgment store.

    A firm's corpus is cached in memory and rebuilt when its fingerprint (count, max id)
    changes, which is fine for hundreds of judgments. The next step up is Postgres full-text
    search behind the same `CaseSource` interface."""

    def __init__(self, sessions: "sessionmaker[Session]", store: JudgmentStore) -> None:
        self._sessions, self._store = sessions, store
        self._cache: dict[uuid.UUID, tuple[tuple[int, int], InMemoryCorpus]] = {}
        self._lock = threading.Lock()

    def source_for(self, firm_id: uuid.UUID) -> CaseSource:
        return _FirmCorpus(self, firm_id)

    def snapshot(self, firm_id: uuid.UUID) -> InMemoryCorpus:
        with self._sessions() as s:
            repo = CaseRepo(s, firm_id)
            fingerprint = repo.fingerprint()
            with self._lock:
                cached = self._cache.get(firm_id)
            if cached is not None and cached[0] == fingerprint:
                return cached[1]
            rows = repo.all()
        corpus = InMemoryCorpus(self._load(firm_id, r) for r in rows if self._readable(firm_id, r))
        with self._lock:
            self._cache[firm_id] = (fingerprint, corpus)
        log.info("corpus_loaded", firm_id=str(firm_id), cases=len(corpus.by_key))
        return corpus

    def _readable(self, firm_id: uuid.UUID, row: CaseRecord) -> bool:
        try:
            self._store.get(firm_id, row.storage_uri)
        except StoreError:
            log.error("case_text_unavailable", firm_id=str(firm_id), citation=row.citation)
            return False  # fail closed: a case whose text cannot be read is not offered
        return True

    def _load(self, firm_id: uuid.UUID, row: CaseRecord) -> Case:
        return Case(
            key=row.case_key,
            citation=row.citation,
            title=row.title,
            court_code=row.court_code,
            year=row.year,
            text=self._store.get(firm_id, row.storage_uri),
        )


class _FirmCorpus:
    """A `CaseSource` bound to one firm. Holds no data itself, so it is always current."""

    def __init__(self, catalog: CorpusCatalog, firm_id: uuid.UUID) -> None:
        self._catalog, self._firm = catalog, firm_id

    def search(
        self, query: str, court: str | None, year_from: int | None, year_to: int | None, limit: int
    ) -> list[dict[str, Any]]:
        return self._catalog.snapshot(self._firm).search(query, court, year_from, year_to, limit)

    def get(self, citation: str) -> Case | None:
        return self._catalog.snapshot(self._firm).get(citation)


def store_case(
    session: Session,
    store: JudgmentStore,
    clock: Clock,
    firm_id: uuid.UUID,
    case: Case,
    *,
    ingested_by: uuid.UUID | None,
) -> bool:
    """Add one judgment to a firm's corpus. Returns False for a duplicate (nothing written).
    The caller commits."""
    repo = CaseRepo(session, firm_id)
    if repo.exists(case.key):
        return False
    uri = store.put(firm_id, case.text)
    now: datetime = clock.now()
    repo.add(
        CaseRecord(
            firm_id=firm_id,
            case_key=case.key,
            citation=case.citation,
            title=case.title,
            court_code=case.court_code,
            year=case.year,
            storage_uri=uri,
            text_sha256=hashlib.sha256(case.text.encode()).hexdigest(),
            char_count=len(case.text),
            ingested_by=ingested_by,
            created_at=now,
        )
    )
    return True
