"""Rule 2: the raw question is never persisted or logged. Only redacted text exists anywhere.

Redaction removes structured identifiers (PIN, phone, email, ID). Names are not detected by
design (the advocate reviews the text), so the sentinels here are identifiers."""

import json
from collections.abc import Callable

import pytest
from kenya_case_research.testing import response, text
from structlog.testing import capture_logs

from tests.conftest import RunEnv, auth, dump_database

RUNS = "/api/v1/runs"
SECRETS = ["0712345678", "A123456789Z", "12345678", "jane.doe@example.test"]
EDIT_SECRETS = ["P987654321K", "0722000111", "87654321"]
RAW = (
    "Advise on veil piercing. Client jane.doe@example.test, phone 0712345678, "
    "PIN A123456789Z, national ID 12345678."
)
REVISED = "Revised: PIN P987654321K, mobile 0722000111, ID 87654321. Veil piercing."


def assert_clean(blob: str, secrets: list[str], where: str) -> None:
    for s in secrets:
        assert s not in blob, f"raw identifier {s!r} leaked into {where}"


def test_raw_question_absent_everywhere(
    make_env: Callable[..., RunEnv],
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    env = make_env([response("end_turn", text("Nothing found."))])
    responses: list[str] = []
    with capture_logs() as logs:
        r = env.client.post(RUNS, json={"question": RAW}, headers=auth())
        responses.append(r.text)
        run_id = r.json()["id"]
        r = env.client.post(
            f"{RUNS}/{run_id}/outbound",
            json={"decision": "edit", "revised_question": REVISED},
            headers=auth(),
        )
        responses.append(r.text)
        responses.append(
            env.client.post(
                f"{RUNS}/{run_id}/outbound", json={"decision": "send"}, headers=auth()
            ).text
        )
        responses.append(env.client.get(f"{RUNS}/{run_id}", headers=auth()).text)
        responses.append(env.client.get(RUNS, headers=auth()).text)

    everything = SECRETS + EDIT_SECRETS
    assert_clean("\n".join(responses), everything, "an API response")
    assert_clean(dump_database(env.engine), everything, "the database")
    assert_clean(json.dumps(logs, default=str), everything, "structured logs")
    assert_clean(caplog.text, everything, "stdlib logs")
    out = capsys.readouterr()
    assert_clean(out.out + out.err, everything, "stdout/stderr")
    assert_clean(json.dumps(env.model.calls), everything, "the model request")
    assert_clean(json.dumps(env.model.calls), [RAW], "the model request")
    # the redacted form is what exists
    assert "[KRA_PIN]" in dump_database(env.engine)


def test_raw_question_absent_after_validation_and_server_errors(
    make_env: Callable[..., RunEnv],
) -> None:
    env = make_env()
    with capture_logs() as logs:
        bad = env.client.post(RUNS, json={"question": RAW, "matter_ref": "x" * 500}, headers=auth())
        malformed = env.client.post(
            RUNS,
            content='{"question": "' + RAW + '"',
            headers={**auth(), "content-type": "application/json"},
        )
    assert bad.status_code == malformed.status_code == 422
    assert_clean(bad.text + malformed.text, SECRETS, "a 422 body")
    assert_clean(json.dumps(logs, default=str), SECRETS, "logs after a 422")
    assert_clean(dump_database(env.engine), SECRETS, "the database after a rejected request")


def test_raw_question_absent_when_the_model_call_fails(make_env: Callable[..., RunEnv]) -> None:
    class Boom:
        def create(self, **_: object) -> None:
            raise RuntimeError(f"upstream error echoing {RAW}")

    env = make_env(model=Boom())
    with capture_logs() as logs:
        run = env.client.post(RUNS, json={"question": RAW}, headers=auth()).json()
        env.client.post(f"{RUNS}/{run['id']}/outbound", json={"decision": "send"}, headers=auth())
        got = env.client.get(f"{RUNS}/{run['id']}", headers=auth())
    assert got.json()["status"] == "failed" and got.json()["failure_reason"] == "internal_error"
    assert_clean(got.text, SECRETS, "the failed run response")
    assert_clean(dump_database(env.engine), SECRETS, "the database after a model failure")
    # the engine logs the error type only, never the message that might echo input
    assert any(e["event"] == "advance_crashed" for e in logs)
