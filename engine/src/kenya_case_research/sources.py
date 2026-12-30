"""Case sources. Implement CaseSource to plug in a licensed API later."""

import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .citations import CITATION_RE, cite_key
from .courts import authority_for


@dataclass
class Case:
    key: str  # canonical, e.g. "[2021] KECA 100"
    citation: str  # display form, e.g. "[2021] KECA 100 (KLR)"
    title: str
    court_code: str
    year: int
    text: str


class CaseSource(Protocol):
    def search(
        self, query: str, court: str | None, year_from: int | None, year_to: int | None, limit: int
    ) -> list[dict[str, Any]]: ...

    def get(self, citation: str) -> Case | None: ...


STOP = {
    "the",
    "and",
    "for",
    "that",
    "with",
    "from",
    "this",
    "are",
    "was",
    "not",
    "who",
    "can",
    "does",
    "under",
    "whether",
    "which",
    "have",
    "has",
}


class InMemoryCorpus:
    """Keyword search over cases held in memory. The one search implementation: the folder
    corpus and the service's per-firm database corpus both build on it."""

    def __init__(self, cases: Iterable[Case] = ()) -> None:
        self.by_key: dict[str, Case] = {c.key: c for c in cases}

    def search(
        self,
        query: str,
        court: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        terms = [
            t for t in re.findall(r"[a-z0-9']+", query.lower()) if len(t) > 2 and t not in STOP
        ]
        phrase = query.lower().strip()
        scored = []
        for case in self.by_key.values():
            if court and case.court_code != court.upper():
                continue
            if year_from and case.year < year_from:
                continue
            if year_to and case.year > year_to:
                continue
            low, title_low = case.text.lower(), case.title.lower()
            score = sum(min(low.count(t), 10) for t in terms)
            score += 3 * sum(t in title_low for t in terms)
            if len(phrase) > 5 and phrase in low:
                score += 15
            if score > 0:
                scored.append((score, case, low))
        scored.sort(key=lambda x: x[0], reverse=True)

        results: list[dict[str, Any]] = []
        for score, case, low in scored[:limit]:
            hits = [low.find(t) for t in terms if low.find(t) != -1]
            pos = min(hits) if hits else 0
            court_name, weight = authority_for(case.court_code)
            results.append(
                {
                    "citation": case.citation,
                    "title": case.title,
                    "court": court_name,
                    "year": case.year,
                    "authority": weight,
                    "relevance_score": score,
                    "snippet": " ".join(case.text[max(0, pos - 150) : pos + 250].split()),
                }
            )
        return results

    def get(self, citation: str) -> Case | None:
        key = cite_key(citation)
        return self.by_key.get(key) if key else None


def parse_judgment(text: str, fallback_title: str = "Untitled judgment") -> Case | None:
    """Read a judgment's neutral citation, court, year and title. None if it has no neutral
    citation (the first 3,000 characters are tried first, then the whole text)."""
    m = CITATION_RE.search(text[:3000]) or CITATION_RE.search(text)
    if not m:
        return None
    key = f"[{m.group(1)}] {m.group(2)} {m.group(3)}"
    title = next((ln.strip() for ln in text.splitlines() if ln.strip()), fallback_title)
    return Case(
        key=key,
        citation=f"{key} (KLR)",
        title=title[:200],
        court_code=m.group(2),
        year=int(m.group(1)),
        text=text,
    )


class LocalCorpus(InMemoryCorpus):
    """Judgments stored as .txt files in a folder the firm controls.

    Do not populate this by scraping Kenya Law: its site prohibits automated
    scraping, bulk extraction and AI training without an NCLR licence.
    """

    def __init__(self, folder: Path, verbose: bool = True):
        loaded: dict[str, Case] = {}
        for path in sorted(Path(folder).glob("*.txt")):
            case = parse_judgment(path.read_text(errors="ignore"), path.stem)
            if case is None:
                if verbose:
                    print(
                        f"[corpus] skipped (no neutral citation found): {path.name}",
                        file=sys.stderr,
                    )
                continue
            loaded[case.key] = case
        super().__init__(loaded.values())
        if verbose:
            print(f"[corpus] loaded {len(self.by_key)} judgments from {folder}", file=sys.stderr)
