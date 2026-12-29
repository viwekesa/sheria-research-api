"""Checkpoint 1: outbound check before anything is sent to the model."""

import re
from typing import Callable

from .audit import audit

PII_PATTERNS = [
    ("KRA_PIN", re.compile(r"\b[AP]\d{9}[A-Z]\b", re.I)),
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?254|0)[17]\d{8}(?!\d)")),
    ("ID_NUMBER", re.compile(r"(?<!\d)\d{7,8}(?!\d)")),
]


def redact(text: str) -> tuple[str, list[str]]:
    """Replace structured identifiers with placeholders. Returns (text, summary)."""
    found = []
    for label, pattern in PII_PATTERNS:
        text, n = pattern.subn(f"[{label}]", text)
        if n:
            found.append(f"{label} x{n}")
    return text, found


def sanitize_query(text: str, input_fn: Callable[[str], str] = input) -> str | None:
    """Redact, then make the advocate confirm the exact outgoing text.

    Returns the approved text, or None if the advocate cancels. Client and party
    NAMES are not auto-detected; the advocate is the control for those.
    """
    while True:
        redacted, found = redact(text)
        print("\n=== OUTBOUND CHECK: this exact text will be sent to the AI service ===")
        print(redacted)
        print(f"\nAuto-redacted: {', '.join(found) if found else 'nothing detected'}")
        print("NOTE: client and party NAMES are not auto-detected. Remove or "
              "generalise anything privileged or identifying.")
        choice = input_fn("[s]end / [e]dit / [c]ancel > ").strip().lower()

        if choice == "s":
            audit({"event": "outbound_approved", "query_sent": redacted})
            return redacted
        if choice == "e":
            text = input_fn("Enter the revised question > ")
            continue
        audit({"event": "outbound_cancelled"})
        return None
