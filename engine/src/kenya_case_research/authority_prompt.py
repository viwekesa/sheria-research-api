"""Console presentation of Checkpoint 2 (the web UI replaces this with approval cards)."""

from collections.abc import Callable

from .courts import authority_for
from .state import ApprovalDecision, Decision, RunState


def console_decisions(state: RunState, input_fn: Callable[[str], str]) -> list[ApprovalDecision]:
    out = []
    for req in state.pending:
        if req.id in state.decisions:
            continue
        court_code = req.case_key.split()[1]
        court_name, weight = authority_for(court_code)
        print("\n=== AUTHORITY SIGN-OFF ===")
        print(f"Citation   : {req.citation}\nCourt      : {court_name}\nWeight     : {weight}")
        print(f"Proposition: {req.proposition}")
        print(f'Quoted     : "{req.quoted_passage}"   [verified verbatim in judgment text]')
        print(f"Relevance  : {req.relevance}")
        choice = input_fn("[a]pprove / [d]eny > ").strip().lower()
        note = input_fn("Note for the file (optional) > ").strip()
        decision = Decision.APPROVE if choice == "a" else Decision.DENY
        out.append(ApprovalDecision(req.id, decision, note))
    return out
