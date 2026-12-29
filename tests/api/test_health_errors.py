from fastapi.testclient import TestClient

from tests.conftest import bearer

PROBLEM = "application/problem+json"
SENTINEL = "SENTINEL-RAW-QUESTION"


def test_health_needs_no_auth(client: TestClient) -> None:
    r = client.get("/api/v1/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert len(r.headers["x-request-id"]) == 32


def test_unknown_route_is_problem_json(client: TestClient) -> None:
    r = client.get("/api/v1/nope")
    assert r.status_code == 404 and r.headers["content-type"].startswith(PROBLEM)
    body = r.json()
    assert body["type"] == "route.not_found" and body["status"] == 404
    assert body["instance"] == "/api/v1/nope" and body["title"]


def test_method_not_allowed_is_problem_json(client: TestClient) -> None:
    r = client.post("/api/v1/health")
    assert r.status_code == 405 and r.json()["type"] == "route.method_not_allowed"


def test_validation_error_does_not_echo_input(client: TestClient) -> None:
    r = client.post(
        "/test/echo?q=" + SENTINEL, json={"question": {"x": SENTINEL}}, headers=bearer("adv-a")
    )
    assert r.status_code == 422 and r.headers["content-type"].startswith(PROBLEM)
    assert SENTINEL not in r.text
    body = r.json()
    assert body["type"] == "request.validation"
    assert body["errors"][0].keys() == {"loc", "msg", "type"}
    assert body["errors"][0]["loc"] == ["body", "question"]


def test_malformed_json_does_not_echo_input(client: TestClient) -> None:
    r = client.post(
        "/test/echo",
        content='{"question": "' + SENTINEL + '"',
        headers={**bearer("adv-a"), "content-type": "application/json"},
    )
    assert r.status_code == 422 and SENTINEL not in r.text


def test_unhandled_error_is_generic_500(client: TestClient) -> None:
    r = client.get("/test/boom")
    assert r.status_code == 500 and r.headers["content-type"].startswith(PROBLEM)
    assert r.json()["type"] == "server.error"
    assert "SENTINEL-INTERNAL" not in r.text and "RuntimeError" not in r.text
