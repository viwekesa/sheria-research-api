"""Neutral-citation parsing, e.g. [2023] KEHC 1234 (KLR)."""

import re

CITATION_RE = re.compile(r"\[(\d{4})\]\s*(KE[A-Z]{2,6})\s+(\d+)(?:\s*\(KLR\))?")


def cite_key(text: str) -> str | None:
    """Canonical key such as '[2023] KEHC 1234', or None if no citation found."""
    m = CITATION_RE.search(text)
    return f"[{m.group(1)}] {m.group(2)} {m.group(3)}" if m else None


def norm_text(s: str) -> str:
    """Normalise quotes, dashes, whitespace and case for verbatim comparison."""
    for a, b in {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
    }.items():
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).strip().lower()
