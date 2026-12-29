import threading
import uuid
from collections.abc import Callable
from typing import Any

from kenya_case_research import machine
from kenya_case_research.ports import ModelResponse
from kenya_case_research.testing import response, text, tool_use
from sqlalchemy import text as sql

from app.db.models import RunRecord
from app.services.advancer import RunAdvancer
from tests.conftest import FIRM_A, USER_A, RunEnv, auth

CITE = "[2021] KECA 100 (KLR)"


class BlockingClient:
    """Blocks inside the model call until released, to hold a run mid-flight."""

    def __init__(self, resp: ModelResponse) -> None:
        self.resp, self.calls = resp, 0
        self.started, self.release = threading.Event(), threading.Event()

    def create(self, **_: Any) -> ModelResponse:
        self.calls += 1
        self.started.set()
        assert self.release.wait(10), "test never released the model call"
        return self.resp


def seed_running_run(env: RunEnv, messages: list[dict[str, Any]] | None = None) -> uuid.UUID:
    """A run already sent and `running`, without scheduling any background work."""
    env.client.get("/api/v1/runs", headers=auth())  # provisions the firm and user
    state = machine.start("seeded redacted question")
    if messages:
        state.messages.extend(messages)
    now = env.clock.now()
    run = RunRecord(
        id=uuid.uuid4(),
        firm_id=FIRM_A,
        created_by=USER_A,
        status="running",
        redacted_question="seeded redacted question",
        redactions=[],
        state=state.to_json(),
        version=1,
        created_at=now,
        updated_at=now,
    )
    with env.sessions() as s:
        s.add(run)
        s.commit()
    return run.id


def advancer(env: RunEnv) -> RunAdvancer:
    adv = env.app.state.services.advancer
    assert adv is not None
    return adv  # type: ignore[no-any-return]


def run_row(env: RunEnv, run_id: uuid.UUID) -> Any:
    with env.engine.connect() as c:
        return c.execute(
            sql(
                "select status, version, locked_by, lease_until, failure_reason from runs "
                "where id = :i"
            ),
            {"i": run_id},
        ).one()


def event_names(env: RunEnv, run_id: uuid.UUID) -> list[str]:
    with env.engine.connect() as c:
        return list(
            c.execute(
                sql("select event from audit_events where run_id = :i order by id"), {"i": run_id}
            ).scalars()
        )


def test_state_is_persisted_after_every_step(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(
        [
            response("tool_use", tool_use("a", "search_cases", query="veil")),
            response("end_turn", text("done")),
        ]
    )
    run_id = seed_running_run(env)
    advancer(env).advance_run(run_id)
    row = run_row(env, run_id)
    assert row.status == "completed" and row.locked_by is None and row.lease_until is None
    # model step, tools finished, model step: three durable checkpoints on top of version 1
    assert row.version == 4
    assert event_names(env, run_id) == ["search", "run_completed"]


def test_double_advance_calls_the_model_once(make_env: Callable[..., RunEnv]) -> None:
    client = BlockingClient(response("end_turn", text("done")))
    env = make_env(model=client)
    run_id = seed_running_run(env)
    worker = threading.Thread(target=advancer(env).advance_run, args=(run_id,))
    worker.start()
    assert client.started.wait(10)
    advancer(env).advance_run(run_id)  # a second trigger while the first holds the lease
    assert client.calls == 1
    client.release.set()
    worker.join(10)
    assert client.calls == 1 and run_row(env, run_id).status == "completed"


def test_cancel_mid_flight_discards_the_models_work(make_env: Callable[..., RunEnv]) -> None:
    client = BlockingClient(response("end_turn", text("an answer nobody should see")))
    env = make_env(model=client)
    run_id = seed_running_run(env)
    worker = threading.Thread(target=advancer(env).advance_run, args=(run_id,))
    worker.start()
    assert client.started.wait(10)

    r = env.client.post(f"/api/v1/runs/{run_id}/cancel", headers=auth())
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    client.release.set()
    worker.join(10)

    row = run_row(env, run_id)
    assert row.status == "cancelled" and row.locked_by is None
    assert "run_completed" not in event_names(env, run_id)
    assert "an answer nobody should see" not in str(
        env.client.get(f"/api/v1/runs/{run_id}", headers=auth()).json()
    )


def test_recover_resumes_runs_left_running_after_a_crash(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("end_turn", text("recovered"))])
    # The process died after saving the assistant's tool_use but before running the tool.
    run_id = seed_running_run(
        env,
        [
            {"role": "assistant", "content": [tool_use("r1", "read_case", citation=CITE)]},
        ],
    )
    assert advancer(env).recover() == 1
    assert run_row(env, run_id).status == "completed"
    assert len(env.model.calls) == 1
    results = env.model.calls[0][-1]["content"]
    assert results[0]["tool_use_id"] == "r1" and not results[0]["is_error"]  # tool re-executed
    assert advancer(env).recover() == 0  # nothing left to recover


def test_recover_skips_runs_with_a_live_lease(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("end_turn", text("x"))])
    run_id = seed_running_run(env)
    with env.sessions() as s:
        s.execute(
            sql("update runs set locked_by='other', lease_until=:t where id=:i"),
            {"t": env.clock.now().replace(year=2027), "i": run_id},
        )
        s.commit()
    assert advancer(env).recover() == 0 and env.model.calls == []


def test_model_failure_marks_run_failed_without_leaking(make_env: Callable[..., RunEnv]) -> None:
    class Boom:
        def create(self, **_: object) -> None:
            raise RuntimeError("secret upstream detail")

    env = make_env(model=Boom())
    run_id = seed_running_run(env)
    advancer(env).advance_run(run_id)
    row = run_row(env, run_id)
    assert row.status == "failed" and row.failure_reason == "internal_error"
    assert "secret upstream detail" not in str(
        env.client.get(f"/api/v1/runs/{run_id}", headers=auth()).json()
    )
    assert event_names(env, run_id) == ["run_failed"]


def test_advancing_a_non_running_run_does_nothing(make_env: Callable[..., RunEnv]) -> None:
    env = make_env([response("end_turn", text("x"))])
    run = env.client.post("/api/v1/runs", json={"question": "q"}, headers=auth()).json()
    advancer(env).advance_run(uuid.UUID(run["id"]))  # still awaiting_outbound_approval
    assert env.model.calls == []
