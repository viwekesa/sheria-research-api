import io
import json
from collections.abc import Iterator
from typing import Any

import pytest
import structlog
from conftest import (
    CollectingAudit,
    FakeClient,
    FakeClock,
    response,
    scripted_input,
    text,
    tool_use,
)
from kenya_case_research import LocalCorpus, run
from kenya_case_research.checkpoints import sanitize_query
from kenya_case_research.logs import configure_logging, scrub_sensitive
from kenya_case_research.machine import (
    RunConfig,
    advance,
    cancel,
    expire_overdue,
    resolve_approvals,
    start,
)
from kenya_case_research.state import ApprovalDecision, Decision
from structlog.testing import capture_logs

QUOTE = "A director is not personally liable for the debts of the company"
CITE = "[2021] KECA 100 (KLR)"
RAW = "Client Wanjiku Kamau 0712345678 ID 12345678 SENTINEL-RAW-QUESTION"


@pytest.fixture(autouse=True)
def _debug_logging() -> Iterator[None]:
    configure_logging("DEBUG")  # the default WARNING filter would hide info events
    yield
    configure_logging()


def events(logs: list[dict[str, Any]]) -> list[str]:
    return [e["event"] for e in logs]


def test_scrubber_omits_sensitive_keys() -> None:
    out = scrub_sensitive(None, "info", {"event": "x", "question": RAW, "n": 3})
    assert out == {"event": "x", "question": "[omitted]", "n": 3}


def test_json_output_is_scrubbed_and_structured() -> None:
    buf = io.StringIO()
    configure_logging("INFO", json_logs=True, stream=buf)
    structlog.get_logger().info("probe", question=RAW, n=1)
    record = json.loads(buf.getvalue())
    assert record["event"] == "probe" and record["level"] == "info" and record["n"] == 1
    assert RAW not in buf.getvalue() and "timestamp" in record
    configure_logging()  # restore default


def test_level_filters_below_threshold() -> None:
    buf = io.StringIO()
    configure_logging("WARNING", stream=buf)
    structlog.get_logger().info("quiet")
    structlog.get_logger().warning("loud")
    assert "quiet" not in buf.getvalue() and "loud" in buf.getvalue()
    configure_logging()


def test_full_run_logs_key_events_and_never_the_question(
    corpus: LocalCorpus, capsys: pytest.CaptureFixture[str]
) -> None:
    client = FakeClient(
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE)),
            response(
                "tool_use",
                tool_use(
                    "s",
                    "save_authority",
                    citation=CITE,
                    proposition="p",
                    quoted_passage=QUOTE,
                    relevance="r",
                ),
            ),
            response("end_turn", text(f"See {CITE}")),
        ]
    )
    with capture_logs() as logs:
        run(RAW, corpus, client=client, input_fn=scripted_input("s", "a", "ok"))
    names = events(logs)
    for expected in (
        "outbound_approved",
        "run_started",
        "model_step",
        "tool_read",
        "approval_requested",
        "approval_decided",
        "run_completed",
    ):
        assert expected in names, expected
    blob = json.dumps(logs, default=str) + capsys.readouterr().err
    for secret in ("Wanjiku", "0712345678", "12345678", "SENTINEL-RAW-QUESTION"):
        assert secret not in blob
    assert all("messages" not in e for e in logs)


def test_outbound_cancel_and_edit_are_logged_without_text() -> None:
    with capture_logs() as logs:
        sanitize_query(RAW, scripted_input("e", "revised SENTINEL-2", "c"), CollectingAudit())
    assert events(logs) == ["outbound_edit_requested", "outbound_cancelled"]
    assert "SENTINEL" not in json.dumps(logs, default=str)
    assert logs[0]["redactions"] == {"PHONE": 1, "ID_NUMBER": 1}


def test_rejections_and_failures_are_warnings(corpus: LocalCorpus) -> None:
    client = FakeClient(
        [
            response(
                "tool_use",
                tool_use("r", "read_case", citation=CITE),
            ),
            response(
                "tool_use",
                tool_use(
                    "s",
                    "save_authority",
                    citation=CITE,
                    proposition="p",
                    quoted_passage="this sentence was invented by the model",
                    relevance="r",
                ),
                tool_use("x", "run_shell", cmd="ls"),
            ),
            response("max_tokens", text("cut")),
        ]
    )
    with capture_logs() as logs:
        state = start("q")
        advance(
            state,
            client=client,
            source=corpus,
            audit=CollectingAudit(),
            clock=FakeClock(),
            cfg=RunConfig(),
        )
    by_event = {e["event"]: e for e in logs}
    assert by_event["quote_not_verbatim"]["log_level"] == "warning"
    assert by_event["unknown_tool_denied"]["tool"] == "run_shell"
    assert by_event["run_failed"]["log_level"] == "error"
    assert by_event["run_failed"]["reason"] == "unexpected_stop_reason:max_tokens"


def test_expiry_and_cancel_are_logged(corpus: LocalCorpus) -> None:
    from datetime import timedelta

    client = FakeClient(
        [
            response("tool_use", tool_use("r", "read_case", citation=CITE)),
            response(
                "tool_use",
                tool_use(
                    "s",
                    "save_authority",
                    citation=CITE,
                    proposition="p",
                    quoted_passage=QUOTE,
                    relevance="r",
                ),
            ),
        ]
    )
    clock, audit = FakeClock(), CollectingAudit()
    cfg = RunConfig()
    state = advance(start("q"), client=client, source=corpus, audit=audit, clock=clock, cfg=cfg)
    clock.advance(cfg.approval_ttl + timedelta(seconds=1))
    with capture_logs() as logs:
        expire_overdue(state, audit=audit, clock=clock)
    assert "approval_expired" in events(logs)
    with capture_logs() as logs:
        cancel(state, audit=audit, clock=clock)
    assert events(logs) == ["run_cancelled"]
    _ = (resolve_approvals, ApprovalDecision, Decision)
