"""Rule 5, enforced for every route.

The test walks the app's real routes and fails if any is neither PUBLIC nor probed here, so a
new endpoint cannot ship without a cross-tenant test. Each probe acts as firm B against firm
A's data and asserts nothing of A's is reached, read or changed."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import Engine
from sqlalchemy import text as sql

from tests.conftest import CORPUS_DIR, FIRM_A, FIRM_B, USER_B, RunEnv, auth
from tests.corpus_helpers import build_corpus
from tests.helpers import CITE_A, QUOTE_A, awaiting_run, get_run, two_authority_script

API = "/api/v1"
PUBLIC = {("GET", f"{API}/health")}  # no auth, no data
UNKNOWN_RUN = UUID("00000000-0000-0000-0000-000000000999")


@dataclass
class World:
    env: RunEnv
    run_id: str  # firm A's run, waiting on two approvals
    approvals: list[str]

    def b(self, role: str = "advocate") -> dict[str, str]:
        return auth(role=role, firm=FIRM_B, user=USER_B)

    def get(self, path: str, role: str = "advocate", **params: Any) -> Any:
        return self.env.client.get(f"{API}{path}", params=params, headers=self.b(role))

    def post(self, path: str, role: str = "advocate", **kw: Any) -> Any:
        return self.env.client.post(f"{API}{path}", headers=self.b(role), **kw)

    def a_is_untouched(self) -> None:
        run = get_run(self.env, self.run_id)
        assert run["status"] == "awaiting_authority_approval"
        assert {a["id"] for a in run["pending_approvals"]} == set(self.approvals)


@pytest.fixture
def world(make_env: Callable[..., RunEnv], db: Engine, tmp_path: Path) -> Iterator[World]:
    corpus = build_corpus(db, tmp_path)  # firm A: two judgments; firm B: one of its own
    env = make_env(
        two_authority_script(), source_for=corpus.source_for, judgment_store=corpus.store
    )
    run_id, approvals = awaiting_run(env)
    yield World(env, run_id, [a["id"] for a in approvals])


def not_found(r: Any, type_: str) -> None:
    assert r.status_code == 404 and r.json()["type"] == type_, r.text


# --- one probe per route -------------------------------------------------------------------


def probe_me(w: World) -> None:
    body = w.get("/me").json()
    assert body["firm"]["id"] == str(FIRM_B)


def probe_create_run(w: World) -> None:
    r = w.post("/runs", json={"question": "q", "firm_id": str(FIRM_A)})  # body firm is ignored
    assert r.status_code == 201
    with w.env.engine.connect() as c:
        owner = c.execute(sql("select firm_id from runs where id = :i"), {"i": r.json()["id"]})
    assert owner.scalar_one() == FIRM_B


def probe_list_runs(w: World) -> None:
    r = w.get("/runs", matter_ref=None)
    assert r.status_code == 200 and r.json()["items"] == []
    assert w.run_id not in r.text


def probe_get_run(w: World) -> None:
    not_found(w.get(f"/runs/{w.run_id}"), "run.not_found")


def probe_outbound(w: World) -> None:
    not_found(w.post(f"/runs/{w.run_id}/outbound", json={"decision": "cancel"}), "run.not_found")
    w.a_is_untouched()


def probe_cancel(w: World) -> None:
    not_found(w.post(f"/runs/{w.run_id}/cancel"), "run.not_found")
    w.a_is_untouched()


def probe_decide(w: World) -> None:
    r = w.post(f"/runs/{w.run_id}/authorities/{w.approvals[0]}", json={"decision": "approve"})
    not_found(r, "run.not_found")
    w.a_is_untouched()


def probe_decide_batch(w: World) -> None:
    body = {"decisions": [{"approval_id": a, "decision": "approve"} for a in w.approvals]}
    not_found(w.post(f"/runs/{w.run_id}/authorities/batch", json=body), "run.not_found")
    w.a_is_untouched()


def probe_note(w: World) -> None:
    not_found(w.get(f"/runs/{w.run_id}/note"), "run.not_found")


def probe_events(w: World) -> None:
    not_found(w.get(f"/runs/{w.run_id}/events"), "run.not_found")


def probe_search_cases(w: World) -> None:
    r = w.get("/cases", query="director personally liable veil", firm_id=str(FIRM_A))
    assert r.status_code == 200 and r.json()["items"] == []
    listing = w.get("/cases").json()["items"]
    assert [i["citation"] for i in listing] == ["[2022] KEHC 900 (KLR)"]  # only B's own


def probe_get_case(w: World) -> None:
    not_found(w.get(f"/cases/{quote(CITE_A, safe='')}"), "case.not_found")


def probe_case_context(w: World) -> None:
    r = w.get(f"/cases/{quote(CITE_A, safe='')}/context", quote=QUOTE_A)
    not_found(r, "case.not_found")


def probe_upload(w: World) -> None:
    """A's judgment is new to B: no 'duplicate' answer that would reveal A holds it."""
    data = (CORPUS_DIR / "case_a.txt").read_bytes()
    r = w.post("/admin/corpus", role="admin", files=[("files", ("a.txt", data, "text/plain"))])
    assert r.json()["results"][0]["status"] == "ingested"
    with w.env.engine.connect() as c:
        rows = c.execute(sql("select firm_id from cases where case_key = '[2021] KECA 100'")).all()
    assert sorted(str(x.firm_id) for x in rows) == sorted([str(FIRM_A), str(FIRM_B)])


def probe_stats(w: World) -> None:
    body = w.get("/admin/corpus/stats", role="admin").json()
    with w.env.engine.connect() as c:
        mine = c.execute(sql("select count(*) from cases where firm_id = :f"), {"f": FIRM_B})
    assert body["total"] == mine.scalar_one() == 1
    assert [c["court_code"] for c in body["by_court"]] == ["KEHC"]


def probe_audit(w: World) -> None:
    mine = w.get("/audit", role="compliance", limit=200).json()["items"]
    assert w.run_id not in str(mine)
    assert w.get("/audit", role="compliance", run_id=w.run_id).json()["items"] == []
    with w.env.engine.connect() as c:
        owners = c.execute(
            sql("select distinct firm_id from audit_events where id = any(:ids)"),
            {"ids": [i["id"] for i in mine]},
        ).scalars()
        assert set(owners) <= {FIRM_B}


PROBES: dict[tuple[str, str], Callable[[World], None]] = {
    ("GET", f"{API}/me"): probe_me,
    ("POST", f"{API}/runs"): probe_create_run,
    ("GET", f"{API}/runs"): probe_list_runs,
    ("GET", f"{API}/runs/{{run_id}}"): probe_get_run,
    ("POST", f"{API}/runs/{{run_id}}/outbound"): probe_outbound,
    ("POST", f"{API}/runs/{{run_id}}/cancel"): probe_cancel,
    ("POST", f"{API}/runs/{{run_id}}/authorities/batch"): probe_decide_batch,
    ("POST", f"{API}/runs/{{run_id}}/authorities/{{approval_id}}"): probe_decide,
    ("GET", f"{API}/runs/{{run_id}}/note"): probe_note,
    ("GET", f"{API}/runs/{{run_id}}/events"): probe_events,
    ("GET", f"{API}/cases"): probe_search_cases,
    ("GET", f"{API}/cases/{{citation}}"): probe_get_case,
    ("GET", f"{API}/cases/{{citation}}/context"): probe_case_context,
    ("POST", f"{API}/admin/corpus"): probe_upload,
    ("GET", f"{API}/admin/corpus/stats"): probe_stats,
    ("GET", f"{API}/audit"): probe_audit,
}


HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def app_routes(env: RunEnv) -> set[tuple[str, str]]:
    """(METHOD, path) for every endpoint, read from the OpenAPI schema (the public contract).
    FastAPI wraps included routers, so `app.routes` does not list their endpoints."""
    paths = env.app.openapi()["paths"]
    return {
        (method.upper(), path)
        for path, ops in paths.items()
        for method in ops
        if method in HTTP_METHODS and path.startswith(API)
    }


def registered_endpoint_count(env: RunEnv) -> int:
    count = 0
    for route in env.app.routes:
        router = getattr(route, "original_router", None)
        count += sum(
            len(r.methods) for r in getattr(router, "routes", []) if isinstance(r, APIRoute)
        )
    return count


def test_every_route_is_probed_or_public(world: World) -> None:
    """Fails closed: a route added without a cross-tenant probe fails this test."""
    routes = app_routes(world.env)
    assert routes, "no routes found: the walker is broken"
    missing = routes - PROBES.keys() - PUBLIC
    assert not missing, f"routes with no cross-tenant probe: {sorted(missing)}"
    stale = (PROBES.keys() | PUBLIC) - routes
    assert not stale, f"probes for routes that no longer exist: {sorted(stale)}"


def test_public_routes_are_exactly_the_data_free_ones(world: World) -> None:
    r = world.env.client.get(f"{API}/health")  # no token
    assert r.status_code == 200 and r.json() == {"status": "ok"}


@pytest.mark.parametrize("route", sorted(PROBES), ids=lambda r: f"{r[0]} {r[1]}")
def test_cross_tenant_probe(world: World, route: tuple[str, str]) -> None:
    PROBES[route](world)
    world.a_is_untouched()


def test_a_run_id_that_does_not_exist_looks_the_same_as_another_firms(world: World) -> None:
    """404 for both, with the same body shape: existence is not revealed."""
    real = world.get(f"/runs/{world.run_id}")
    fake = world.get(f"/runs/{UNKNOWN_RUN}")
    assert real.status_code == fake.status_code == 404
    assert real.json()["type"] == fake.json()["type"]
    assert set(real.json()) == set(fake.json())


def test_no_endpoint_is_hidden_from_the_schema(world: World) -> None:
    """A route with `include_in_schema=False` would escape the matrix above."""
    registered = registered_endpoint_count(world.env)
    assert registered > 0, "could not read the registered routes: the walker is broken"
    assert registered == len(app_routes(world.env))
