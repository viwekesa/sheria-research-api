"""Checkpoint 1: outbound check before anything is sent to the model."""

import re
from collections.abc import Callable
from dataclasses import dataclass

from .audit import JsonlAuditSink
from .logs import get_logger
from .ports import AuditEvent, AuditSink

log = get_logger(__name__)

PII_PATTERNS = [
    ("KRA_PIN", re.compile(r"\b[AP]\d{9}[A-Z]\b", re.I)),
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?254|0)[17]\d{8}(?!\d)")),
    ("ID_NUMBER", re.compile(r"(?<!\d)\d{7,8}(?!\d)")),
]


@dataclass(frozen=True)
class Redaction:
    label: str
    count: int


def redact(text: str) -> tuple[str, list[Redaction]]:
    """Replace structured identifiers with placeholders. Returns (text, redactions)."""
    found: list[Redaction] = []
    for label, pattern in PII_PATTERNS:
        text, n = pattern.subn(f"[{label}]", text)
        if n:
            found.append(Redaction(label, n))
    return text, found


def sanitize_query(
    text: str, input_fn: Callable[[str], str] = input, audit: AuditSink | None = None
) -> str | None:
    """Console flow: redact, then make the advocate confirm the exact outgoing text.

    Returns the approved text, or None if the advocate cancels. Client and party
    NAMES are not auto-detected; the advocate is the control for those.
    """
    sink = audit or JsonlAuditSink()
    while True:
        redacted, found = redact(text)
        summary = ", ".join(f"{r.label} x{r.count}" for r in found) or "nothing detected"
        print("\n=== OUTBOUND CHECK: this exact text will be sent to the AI service ===")
        print(redacted)
        print(f"\nAuto-redacted: {summary}")
        print(
            "NOTE: client and party NAMES are not auto-detected. Remove or "
            "generalise anything privileged or identifying."
        )
        choice = input_fn("[s]end / [e]dit / [c]ancel > ").strip().lower()

        counts = {r.label: r.count for r in found}
        if choice == "s":
            sink.emit(AuditEvent("outbound_approved", {"query_sent": redacted}))
            log.info("outbound_approved", chars=len(redacted), redactions=counts)
            return redacted
        if choice == "e":
            log.info("outbound_edit_requested", redactions=counts)
            text = input_fn("Enter the revised question > ")
            continue
        sink.emit(AuditEvent("outbound_cancelled"))
        log.info("outbound_cancelled", redactions=counts)
        return None
