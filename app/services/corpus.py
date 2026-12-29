"""Per-firm case sources. Until the corpus slice lands, every firm sees an empty corpus."""

from typing import Any

from kenya_case_research.sources import Case


class EmptyCorpus:
    """Fail closed: no judgments are searchable or readable."""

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
