import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

from kenya_case_research.testing import FakeClient, FakeClock
from sqlalchemy import text as sql

from app.core.config import AppEnv, Settings
from app.db.session import make_session_factory
from app.main import create_app
from tests.conftest import RecordingSource, RunEnv, auth
from tests.helpers import RUNS, awaiting_run, events, get_run, two_authority_script
from tests.services.test_advancer import seed_running_run


def sweeper(env: RunEnv) -> Any:
    return env.app.state.services.sweeper


def test_sweeper_expires_unread_outbound_questions(make_env: Callable[..., RunEnv]) -> None:
    env = make_env()
    run = env.client.post(RUNS, json={"question": "q"}, headers=auth()).json()
    assert sweeper(env).run_once().outbound_expired == 0  # not overdue yet
    env.clock.advance(timedelta(hours=25))
    assert sweeper(env).run_once().outbound_expired == 1
    assert sweeper(env).run_once().outbound_expired == 0  # idempotent
    assert get_run(env, run["id"])["status"] == "expired"
    assert events(env, run["id"]) == ["run_created", "run_expired"]
    assert env.model.calls == []
    with env.engine.connect() as c:
        actor = c.execute(sql("select actor_type from audit_events where event='run_expired'"))
        assert actor.scalar_one() == "system"


def test_sweeper_leaves_fresh_approvals_alone(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    env.clock.advance(timedelta(hours=23))
    result = sweeper(env).run_once()
    assert (result.approvals_expired, result.runs_advanced) == (0, 0)
    assert get_run(env, run_id)["status"] == "awaiting_authority_approval"


def test_sweeper_resumes_stranded_runs(make_env: Callable[..., RunEnv]) -> None:
    from kenya_case_research.testing import response, text

    env = make_env([response("end_turn", text("resumed"))])
    run_id = seed_running_run(env)
    assert sweeper(env).run_once().runs_advanced == 1
    assert get_run(env, str(run_id))["status"] == "completed"


def test_two_sweepers_expire_each_approval_once(make_env: Callable[..., RunEnv]) -> None:
    env = make_env(two_authority_script())
    run_id, _ = awaiting_run(env)
    env.clock.advance(timedelta(hours=25))
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: sweeper(env).run_once(), range(2)))
    assert events(env, run_id).count("authority_expired") == 2  # two approvals, once each
    assert len(env.model.calls) == 3  # and the model resumed exactly once
    assert get_run(env, run_id)["status"] == "completed"


def test_the_background_loop_sweeps_on_its_own(db: Any) -> None:
    """The lifespan task, not a test, expires the overdue question."""
    from fastapi.testclient import TestClient

    clock, source = FakeClock(), RecordingSource()
    settings = Settings(app_env=AppEnv.DEV, log_level="WARNING", sweep_interval_seconds=1)
    app = create_app(
        settings,
        session_factory=make_session_factory(db),
        model_client=FakeClient([]),
        source_for=source,
        clock=clock,
    )
    with TestClient(app) as client:
        run = client.post(RUNS, json={"question": "q"}, headers=auth()).json()
        clock.advance(timedelta(hours=25))
        deadline = time.monotonic() + 8
        status = ""
        while time.monotonic() < deadline and status != "expired":
            time.sleep(0.3)
            with db.connect() as c:
                status = c.execute(
                    sql("select status from runs where id = :i"), {"i": run["id"]}
                ).scalar_one()
        assert status == "expired"
