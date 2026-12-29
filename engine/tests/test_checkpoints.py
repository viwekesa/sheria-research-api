import json

from conftest import scripted_input
from kenya_case_research import config
from kenya_case_research.checkpoints import Redaction, redact, sanitize_query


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
    edited = sanitize_query("x 12345678", scripted_input("e", "clean question", "s"))
    assert edited == "clean question"
    assert sanitize_query("anything", scripted_input("c")) is None
    events = [json.loads(line)["event"] for line in config.audit_path().read_text().splitlines()]
    assert events == ["outbound_approved", "outbound_cancelled"]


def test_redact_returns_structured_counts():
    out, found = redact("a@b.co and c@d.co call 0712345678")
    assert out == "[EMAIL] and [EMAIL] call [PHONE]"
    assert found == [Redaction("EMAIL", 2), Redaction("PHONE", 1)]


def test_spaced_phone_is_a_known_miss():
    # Known limitation (ENGINE_DESIGN section 10): the advocate is the control.
    out, found = redact("call 0712 345 678")
    assert out == "call 0712 345 678" and found == []
