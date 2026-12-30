"""Serialisable run state. Everything needed to resume a research run lives here."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class RunStatus(StrEnum):
    AWAITING_OUTBOUND_APPROVAL = "awaiting_outbound_approval"
    RUNNING = "running"
    AWAITING_AUTHORITY_APPROVAL = "awaiting_authority_approval"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"
    EXPIRED = "expired"


TERMINAL = frozenset(
    {RunStatus.COMPLETED, RunStatus.CANCELLED, RunStatus.FAILED, RunStatus.EXPIRED}
)


class Decision(StrEnum):
    APPROVE = "approve"
    DENY = "deny"
    EXPIRED = "expired"  # no decision before expires_at; always treated as a denial


class InvalidTransition(Exception):
    """The requested change is not allowed from the run's current state."""


class UnknownApproval(InvalidTransition):
    """The approval id is not pending on this run."""


@dataclass(frozen=True)
class ApprovalRequest:
    """Created only after the verbatim-quote check has passed."""

    id: str
    tool_use_id: str
    citation: str
    case_key: str
    proposition: str
    quoted_passage: str
    relevance: str
    expires_at: datetime

    def to_json(self) -> dict[str, Any]:
        return {**self.__dict__, "expires_at": self.expires_at.isoformat()}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "ApprovalRequest":
        return cls(**{**d, "expires_at": datetime.fromisoformat(d["expires_at"])})


@dataclass(frozen=True)
class ApprovalDecision:
    approval_id: str
    decision: Decision
    note: str = ""
    decided_by: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {**self.__dict__, "decision": self.decision.value}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "ApprovalDecision":
        return cls(**{**d, "decision": Decision(d["decision"])})


@dataclass(frozen=True)
class SavedAuthority:
    key: str
    citation: str
    proposition: str
    quote: str
    note: str

    def to_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class RunState:
    """Contains only the redacted, advocate-approved question; never the raw text."""

    status: RunStatus
    redacted_question: str
    messages: list[dict[str, Any]]  # plain dicts, never SDK objects
    opened: dict[str, int] = field(default_factory=dict)  # case key -> turn first opened
    saved: list[SavedAuthority] = field(default_factory=list)
    pending: list[ApprovalRequest] = field(default_factory=list)
    decisions: dict[str, ApprovalDecision] = field(default_factory=dict)
    turn_results: dict[str, dict[str, Any]] = field(default_factory=dict)  # tool_use_id -> result
    turn: int = 0
    final_text: str | None = None
    failure_reason: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "redacted_question": self.redacted_question,
            "messages": self.messages,
            "opened": self.opened,
            "saved": [s.to_json() for s in self.saved],
            "pending": [p.to_json() for p in self.pending],
            "decisions": {k: d.to_json() for k, d in self.decisions.items()},
            "turn_results": self.turn_results,
            "turn": self.turn,
            "final_text": self.final_text,
            "failure_reason": self.failure_reason,
        }

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "RunState":
        return cls(
            status=RunStatus(d["status"]),
            redacted_question=d["redacted_question"],
            messages=d["messages"],
            opened=dict(d["opened"]),
            saved=[SavedAuthority(**s) for s in d["saved"]],
            pending=[ApprovalRequest.from_json(p) for p in d["pending"]],
            decisions={k: ApprovalDecision.from_json(v) for k, v in d["decisions"].items()},
            turn_results=d["turn_results"],
            turn=d["turn"],
            final_text=d["final_text"],
            failure_reason=d["failure_reason"],
        )
