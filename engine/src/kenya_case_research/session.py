"""Tool execution plus Checkpoint 2 (authority sign-off) and Checkpoint 3 (citation audit)."""

import json
from typing import Any, Callable

from . import config
from .audit import audit
from .citations import CITATION_RE, norm_text
from .courts import authority_for
from .sources import Case, CaseSource


class ResearchSession:
    def __init__(self, source: CaseSource, input_fn: Callable[[str], str] = input):
        self.source = source
        self.input_fn = input_fn
        self.opened: dict[str, Case] = {}
        self.saved: list[dict[str, Any]] = []

    def handle(self, block) -> dict[str, Any]:
        """Execute one tool_use block and return the matching tool_result."""

        def result(content: Any, is_error: bool = False) -> dict[str, Any]:
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False)
            return {"type": "tool_result", "tool_use_id": block.id,
                    "content": content, "is_error": is_error}

        args = block.input
        try:
            if block.name == "search_cases":
                hits = self.source.search(
                    args["query"], args.get("court"), args.get("year_from"),
                    args.get("year_to"), limit=config.SEARCH_LIMIT)
                audit({"event": "search", "args": args, "n_hits": len(hits)})
                return result(hits or "No matching judgments in the corpus.")

            if block.name == "read_case":
                case = self.source.get(args["citation"])
                if not case:
                    return result("Not found. Use the neutral citation, "
                                  "e.g. [2021] KEHC 123 (KLR).", True)
                self.opened[case.key] = case
                offset = int(args.get("offset") or 0)
                chunk = case.text[offset: offset + config.CHUNK_CHARS]
                nxt = offset + config.CHUNK_CHARS
                court_name, weight = authority_for(case.court_code)
                audit({"event": "read", "citation": case.citation, "offset": offset})
                return result({
                    "citation": case.citation, "title": case.title,
                    "court": court_name, "authority": weight,
                    "total_chars": len(case.text), "offset": offset,
                    "next_offset": nxt if nxt < len(case.text) else None,
                    "text": chunk,
                })

            if block.name == "save_authority":
                return self._save_authority(args, result)

            return result(f"Unknown tool {block.name}", True)
        except Exception as e:  # report to the model; don't crash the loop
            audit({"event": "tool_error", "tool": block.name, "error": str(e)})
            return result(f"Tool failed: {e}", True)

    # --- Checkpoint 2 -------------------------------------------------------
    def _save_authority(self, args, result):
        case = self.source.get(args["citation"])
        if not case or case.key not in self.opened:
            return result("You must open this case with read_case before saving it.", True)

        quote = args["quoted_passage"].strip()
        if len(quote) < 20:
            return result("quoted_passage is too short; quote the operative passage.", True)

        # Programmatic gate first: the quote must really be in the judgment.
        if norm_text(quote) not in norm_text(case.text):
            audit({"event": "quote_not_found", "citation": case.citation})
            return result(
                "REJECTED: quoted_passage does not appear verbatim in the judgment. "
                "Copy the exact words, or re-read the case.", True)

        court_name, weight = authority_for(case.court_code)
        print("\n=== AUTHORITY SIGN-OFF ===")
        print(f"Case       : {case.title}\nCitation   : {case.citation}")
        print(f"Court      : {court_name}\nWeight     : {weight}")
        print(f"Proposition: {args['proposition']}")
        print(f"Quoted     : \"{quote}\"   [verified verbatim in judgment text]")
        print(f"Relevance  : {args['relevance']}")
        choice = self.input_fn("[a]pprove / [d]eny > ").strip().lower()
        note = self.input_fn("Note for the file (optional) > ").strip()

        if choice != "a":
            audit({"event": "authority_denied", "citation": case.citation, "note": note})
            return result(f"The advocate rejected this authority. Note: {note or 'none'}. "
                          "Do not rely on it.", True)

        self.saved.append({"key": case.key, "citation": case.citation,
                           "proposition": args["proposition"], "quote": quote,
                           "note": note})
        audit({"event": "authority_approved", "citation": case.citation, "note": note})
        return result("Approved and recorded.")

    # --- Checkpoint 3 -------------------------------------------------------
    def citation_audit(self, final_text: str) -> str:
        approved = {s["key"] for s in self.saved}
        cited = {f"[{y}] {c} {n}" for y, c, n in CITATION_RE.findall(final_text)}
        lines = ["", "=== CITATION AUDIT ==="]
        if not cited:
            lines.append("No neutral citations found in the answer.")
        for key in sorted(cited):
            if key in approved:
                status = "VERIFIED   opened this session and approved by advocate"
            elif key in self.opened:
                status = "PARTIAL    opened but NOT approved - check before relying"
            else:
                status = "UNVERIFIED not opened this session - possible hallucination"
            lines.append(f"  {key}: {status}")
        lines.append("Subsequent history (appeals/overruling) is NOT checked by this tool.")
        return "\n".join(lines)
