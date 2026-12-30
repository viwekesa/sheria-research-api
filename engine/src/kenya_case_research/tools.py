"""Tool execution. No I/O and no prompting: save_authority returns a request for approval."""

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from .citations import norm_text
from .courts import authority_for
from .logs import get_logger
from .ports import AuditEvent, AuditSink, Clock
from .sources import CaseSource
from .state import ApprovalRequest, RunState

MIN_QUOTE_CHARS = 20
log = get_logger(__name__)


def tool_result(tool_use_id: str, content: Any, is_error: bool = False) -> dict[str, Any]:
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": content,
        "is_error": is_error,
    }


@dataclass(frozen=True)
class Result:
    content: dict[str, Any]  # a tool_result block


@dataclass(frozen=True)
class NeedsApproval:
    request: ApprovalRequest


ToolOutcome = Result | NeedsApproval


class ToolExecutor:
    """Runs the model's three tools. Anything else is denied (fail closed)."""

    def __init__(
        self,
        source: CaseSource,
        audit: AuditSink,
        clock: Clock,
        *,
        approval_ttl: timedelta,
        search_limit: int = 8,
        chunk_chars: int = 15_000,
    ) -> None:
        self._source = source
        self._audit = audit
        self._clock = clock
        self._ttl = approval_ttl
        self._search_limit = search_limit
        self._chunk = chunk_chars

    def execute(self, block: Mapping[str, Any], state: RunState) -> ToolOutcome:
        tid = str(block["id"])
        name = block.get("name")
        args: dict[str, Any] = block.get("input") or {}
        try:
            if name == "search_cases":
                return Result(self._search(tid, args))
            if name == "read_case":
                return Result(self._read(tid, args, state))
            if name == "save_authority":
                return self._save(tid, args, state)
            log.warning("unknown_tool_denied", tool=name)
            return Result(tool_result(tid, f"Unknown tool {name}", True))
        except Exception as e:  # report to the model; never crash the run
            log.warning("tool_error", tool=name, error_type=type(e).__name__, exc_info=True)
            self._audit.emit(AuditEvent("tool_error", {"tool": name, "error": str(e)}))
            return Result(tool_result(tid, f"Tool failed: {e}", True))

    def _search(self, tid: str, args: dict[str, Any]) -> dict[str, Any]:
        hits = self._source.search(
            args["query"],
            args.get("court"),
            args.get("year_from"),
            args.get("year_to"),
            limit=self._search_limit,
        )
        self._audit.emit(AuditEvent("search", {"args": args, "n_hits": len(hits)}))
        log.info(
            "tool_search",
            n_hits=len(hits),
            query_chars=len(str(args["query"])),
            court=args.get("court"),
        )
        return tool_result(tid, hits or "No matching judgments in the corpus.")

    def _read(self, tid: str, args: dict[str, Any], state: RunState) -> dict[str, Any]:
        case = self._source.get(args["citation"])
        if not case:
            log.info("tool_read_not_found")
            return tool_result(
                tid, "Not found. Use the neutral citation, e.g. [2021] KEHC 123 (KLR).", True
            )
        state.opened.setdefault(case.key, state.turn)
        offset = int(args.get("offset") or 0)
        nxt = offset + self._chunk
        court_name, weight = authority_for(case.court_code)
        self._audit.emit(AuditEvent("read", {"citation": case.citation, "offset": offset}))
        log.info("tool_read", citation=case.citation, offset=offset, total_chars=len(case.text))
        return tool_result(
            tid,
            {
                "citation": case.citation,
                "title": case.title,
                "court": court_name,
                "authority": weight,
                "total_chars": len(case.text),
                "offset": offset,
                "next_offset": nxt if nxt < len(case.text) else None,
                "text": case.text[offset:nxt],
            },
        )

    def _save(self, tid: str, args: dict[str, Any], state: RunState) -> ToolOutcome:
        case = self._source.get(args["citation"])
        # Read-before-cite: the case must have been opened in an EARLIER turn, so the
        # model has actually seen the text it is quoting.
        opened_at = state.opened.get(case.key) if case else None
        if case is None or opened_at is None or opened_at >= state.turn:
            log.warning(
                "save_rejected_not_read",
                known_case=case is not None,
                opened_this_turn=opened_at == state.turn,
            )
            return Result(
                tool_result(
                    tid,
                    "You must open this case with read_case (in an earlier step) before saving it.",
                    True,
                )
            )

        quote = str(args["quoted_passage"]).strip()
        if len(quote) < MIN_QUOTE_CHARS:
            log.warning("save_rejected_short_quote", citation=case.citation, chars=len(quote))
            return Result(
                tool_result(tid, "quoted_passage is too short; quote the operative passage.", True)
            )

        # Programmatic gate first: no human time is spent on a quote that is not there.
        if norm_text(quote) not in norm_text(case.text):
            self._audit.emit(AuditEvent("quote_not_found", {"citation": case.citation}))
            log.warning("quote_not_verbatim", citation=case.citation, quote_chars=len(quote))
            return Result(
                tool_result(
                    tid,
                    "REJECTED: quoted_passage does not appear verbatim in the judgment. "
                    "Copy the exact words, or re-read the case.",
                    True,
                )
            )

        log.info("quote_verified", citation=case.citation, quote_chars=len(quote))
        return NeedsApproval(
            ApprovalRequest(
                id=str(uuid.uuid4()),
                tool_use_id=tid,
                citation=case.citation,
                case_key=case.key,
                proposition=str(args["proposition"]),
                quoted_passage=quote,
                relevance=str(args["relevance"]),
                expires_at=self._clock.now() + self._ttl,
            )
        )
