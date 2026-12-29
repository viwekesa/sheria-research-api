"""Kenyan court hierarchy, computed in code so the model never guesses.

This table is simplified. A Kenyan advocate should review and adjust it.
"""

COURT_LEVELS: dict[str, tuple[str, str]] = {
    "KESC": ("Supreme Court", "BINDING on all other courts (Constitution of Kenya, art. 163(7))."),
    "KECA": (
        "Court of Appeal",
        "BINDING on the High Court, courts of equal status to it, and "
        "subordinate courts. Persuasive before the Supreme Court.",
    ),
    "KEHC": (
        "High Court",
        "BINDING on subordinate courts; only PERSUASIVE for other High "
        "Court benches and courts of equal status.",
    ),
    "KEELC": (
        "Environment and Land Court",
        "Court of equal status to the High Court (art. 162(2)): "
        "PERSUASIVE for other first-instance superior courts.",
    ),
    "KEELRC": (
        "Employment and Labour Relations Court",
        "Court of equal status to the High Court (art. 162(2)): "
        "PERSUASIVE for other first-instance superior courts.",
    ),
}


def authority_for(court_code: str) -> tuple[str, str]:
    return COURT_LEVELS.get(
        court_code, (f"Unrecognised court code {court_code}", "Check status manually.")
    )
