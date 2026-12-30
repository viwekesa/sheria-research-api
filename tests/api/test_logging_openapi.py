import io
import json
import logging

from fastapi.testclient import TestClient
from kenya_case_research.logs import configure_logging
from structlog.testing import capture_logs

from app.core.config import AppEnv, Settings
from app.core.logging import route_stdlib_logging
from app.export_openapi import render_openapi
from app.main import create_app
from tests.conftest import bearer, dev_token

SENTINEL = "SENTINEL-RAW-QUESTION"


def test_request_log_has_no_body_or_query(client: TestClient) -> None:
    with capture_logs() as logs:
        client.post(
            "/test/echo?q=" + SENTINEL, json={"question": SENTINEL}, headers=bearer("adv-a")
        )
    entry = next(e for e in logs if e["event"] == "http_request")
    assert entry["method"] == "POST" and entry["status"] == 200
    assert entry["path"] == "/test/echo" and "duration_ms" in entry
    assert SENTINEL not in json.dumps(logs, default=str)


def test_request_log_carries_request_and_principal_ids() -> None:
    buf = io.StringIO()
    app = create_app(Settings(app_env=AppEnv.DEV, log_level="INFO", json_logs=True))
    with TestClient(app) as c:
        configure_logging("INFO", json_logs=True, stream=buf)  # after startup re-applies logging
        c.get("/api/v1/me", headers=bearer(dev_token()))
    line = next(json.loads(x) for x in buf.getvalue().splitlines() if '"http_request"' in x)
    assert line["status"] == 200 and line["role"] == "advocate"
    assert line["firm_id"] and line["user_id"] and len(line["request_id"]) == 32


def test_auth_failure_is_logged_without_token(client: TestClient) -> None:
    with capture_logs() as logs:
        client.get("/api/v1/me", headers=bearer("super-secret-token-value"))
    assert any(e["event"] == "auth_failed" and e["log_level"] == "warning" for e in logs)
    assert "super-secret-token-value" not in json.dumps(logs, default=str)


def test_server_error_is_logged_with_traceback_not_returned(client: TestClient) -> None:
    with capture_logs() as logs:
        client.get("/test/boom")
    entry = next(e for e in logs if e["event"] == "unhandled_exception")
    assert entry["log_level"] == "error" and entry["exc_info"]
    assert next(e for e in logs if e["event"] == "http_request")["status"] == 500


def test_stdlib_logs_are_routed_through_structlog() -> None:
    buf = io.StringIO()
    route_stdlib_logging("INFO", json_logs=True, stream=buf)
    logging.getLogger("uvicorn.error").info("server up")
    logging.getLogger("uvicorn.access").info("GET /secret?q=SENTINEL 200")
    out = buf.getvalue()
    record = json.loads(out.splitlines()[0])
    assert record["event"] == "server up" and record["level"] == "info"
    assert "SENTINEL" not in out  # uvicorn's access log (with query strings) is silenced


def test_openapi_is_deterministic_and_problem_json() -> None:
    a, b = render_openapi(), render_openapi()
    assert a == b
    spec = json.loads(a)
    assert spec["info"]["title"] == "Kenya Legal Research API"
    assert {"/api/v1/health", "/api/v1/me"} <= set(spec["paths"])
    assert "HTTPValidationError" not in spec["components"]["schemas"]
    assert "ProblemDetails" in spec["components"]["schemas"]
    me = spec["paths"]["/api/v1/me"]["get"]["responses"]
    assert "application/problem+json" in me["401"]["content"]
    assert "application/json" not in me["401"]["content"]
    assert spec["components"]["securitySchemes"]


def test_committed_openapi_matches_code() -> None:
    from pathlib import Path

    committed = Path(__file__).parents[2] / "openapi.json"
    assert committed.read_text() == render_openapi(), (
        "openapi.json is stale: run `uv run python -m app.export_openapi > openapi.json`"
    )
