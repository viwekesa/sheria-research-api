"""Scenario helpers shared by the approval, sweeper and tenancy tests."""

import uuid
from typing import Any

from kenya_case_research.ports import ModelResponse
from kenya_case_research.testing import response, text, tool_use
from sqlalchemy import text as sql

from tests.conftest import RunEnv, auth

RUNS = "/api/v1/runs"
CITE_A, CITE_B = "[2021] KECA 100 (KLR)", "[2019] KEHC 555 (KLR)"
QUOTE_A = "A director is not personally liable for the debts of the company"
QUOTE_B = "Directors owe fiduciary duties to the company"


def save(call_id: str, cite: str = CITE_A, quote: str = QUOTE_A) -> dict[str, Any]:
    return tool_use(
        call_id,
        "save_authority",
        citation=cite,
        proposition=f"prop {call_id}",
        quoted_passage=quote,
        relevance="relevant",
    )


def two_authority_script(final: str | None = None) -> list[ModelResponse]:
    """Turn 1 reads both cases; turn 2 saves both and also searches (3 tool_use in one turn);
    turn 3 answers citing both plus one case that was never opened."""
    answer = final or f"See {CITE_A} and {CITE_B}; also [2020] KEHC 9 (KLR)."
    return [
        response(
            "tool_use",
            tool_use("r1", "read_case", citation=CITE_A),
            tool_use("r2", "read_case", citation=CITE_B),
        ),
        response(
            "tool_use",
            save("s1"),
            save("s2", CITE_B, QUOTE_B),
            tool_use("q", "search_cases", query="veil"),
        ),
        response("end_turn", text(answer)),
    ]


def create_and_send(env: RunEnv, question: str = "director liability and the veil") -> str:
    r = env.client.post(RUNS, json={"question": question}, headers=auth())
    run_id: str = r.json()["id"]
    env.client.post(f"{RUNS}/{run_id}/outbound", json={"decision": "send"}, headers=auth())
    return run_id


def get_run(env: RunEnv, run_id: str, **who: Any) -> dict[str, Any]:
    body: dict[str, Any] = env.client.get(f"{RUNS}/{run_id}", headers=auth(**who)).json()
    return body


def awaiting_run(env: RunEnv) -> tuple[str, list[dict[str, Any]]]:
    """A run waiting for the advocate on two authorities."""
    run_id = create_and_send(env)
    run = get_run(env, run_id)
    assert run["status"] == "awaiting_authority_approval", run
    return run_id, run["pending_approvals"]


def decide(
    env: RunEnv,
    run_id: str,
    approval_id: str,
    decision: str = "approve",
    note: str | None = None,
    key: str | None = None,
    **who: Any,
) -> Any:
    headers = {**auth(**who), **({"Idempotency-Key": key} if key else {})}
    return env.client.post(
        f"{RUNS}/{run_id}/authorities/{approval_id}",
        json={"decision": decision, **({"note": note} if note else {})},
        headers=headers,
    )


def audit(env: RunEnv, run_id: str) -> list[tuple[str, str | None]]:
    """(event, actor_id) pairs in order."""
    with env.engine.connect() as c:
        rows = c.execute(
            sql("select event, actor_id from audit_events where run_id = :r order by id"),
            {"r": uuid.UUID(run_id)},
        ).all()
    return [(r.event, str(r.actor_id) if r.actor_id else None) for r in rows]


def events(env: RunEnv, run_id: str) -> list[str]:
    return [e for e, _ in audit(env, run_id)]


def parse_sse(body: str) -> list[dict[str, Any]]:
    """Parse a text/event-stream body into {id, event, data} (comments and retry skipped)."""
    import json

    out: list[dict[str, Any]] = []
    for block in body.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if ": " in line and line[0] != ":"
        )
        if "event" in fields:
            out.append(
                {
                    "id": int(fields["id"]),
                    "event": fields["event"],
                    "data": json.loads(fields["data"]),
                }
            )
    return out


def sse(env: RunEnv, run_id: str, last_id: int | None = None, **who: Any) -> list[dict[str, Any]]:
    headers = auth(**who)
    if last_id is not None:
        headers["Last-Event-ID"] = str(last_id)
    r = env.client.get(f"{RUNS}/{run_id}/events", headers=headers)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    return parse_sse(r.text)


def names(stream: list[dict[str, Any]]) -> list[str]:
    """Compact view of a stream: event name, plus the status for run.status."""
    return [
        f"status:{e['data']['status']}" if e["event"] == "run.status" else e["event"]
        for e in stream
    ]
