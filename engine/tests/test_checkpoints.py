import json

from kenya_case_research import config
from kenya_case_research.checkpoints import redact, sanitize_query
from conftest import scripted_input


def test_redact_identifiers():
    out, found = redact("ID 12345678, PIN A123456789Z, 0712345678, +254722000111, a@b.co")
    assert out == "ID [ID_NUMBER], PIN [KRA_PIN], [PHONE], [PHONE], [EMAIL]"
    assert len(found) == 4


def test_redact_leaves_normal_text():
    out, found = redact("Civil Appeal E1 of 2020 concerning directors")
    assert out == "Civil Appeal E1 of 2020 concerning directors" and found == []


def test_send_logs_only_redacted_text():
    sent = sanitize_query("call 0712345678", scripted_input("s"))
    assert sent == "call [PHONE]"
    log = config.audit_path().read_text()
    assert "0712345678" not in log and "[PHONE]" in log


def test_edit_then_send_and_cancel():
    assert sanitize_query("x 12345678", scripted_input("e", "clean question", "s")) == "clean question"
    assert sanitize_query("anything", scripted_input("c")) is None
    events = [json.loads(l)["event"] for l in config.audit_path().read_text().splitlines()]
    assert events == ["outbound_approved", "outbound_cancelled"]
