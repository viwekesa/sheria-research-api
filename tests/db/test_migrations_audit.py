import uuid

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app.db.models import Base


@pytest.fixture
def audit_row(db: Engine) -> int:
    with db.begin() as c:  # committed before the test body runs
        return c.execute(
            text(
                "insert into audit_events (ts, firm_id, actor_type, event, detail) "
                "values (now(), :f, 'system', 'probe', '{}') returning id"
            ),
            {"f": uuid.uuid4()},
        ).scalar_one()


def test_models_match_migrations(db_engine: Engine) -> None:
    with db_engine.connect() as c:
        diff = compare_metadata(MigrationContext.configure(c), Base.metadata)
    assert diff == [], f"models and migrations disagree: {diff}"


@pytest.mark.parametrize(
    "statement",
    [
        "update audit_events set event = 'tampered'",
        "delete from audit_events",
        "truncate audit_events",
    ],
)
def test_audit_events_are_append_only_even_for_the_owner(
    db: Engine, audit_row: int, statement: str
) -> None:
    with pytest.raises(DBAPIError, match="append-only"), db.begin() as c:
        c.execute(text(statement))
    with db.connect() as c:
        assert c.execute(text("select event from audit_events")).scalar_one() == "probe"


def test_application_role_can_only_insert_and_select(db: Engine, audit_row: int) -> None:
    role = "kcr_app_test"
    with db.begin() as c:
        c.execute(text(f"DROP ROLE IF EXISTS {role}"))
        c.execute(text(f"CREATE ROLE {role}"))
        c.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
        c.execute(text(f"GRANT INSERT, SELECT ON audit_events TO {role}"))
        c.execute(text(f"GRANT USAGE ON SEQUENCE audit_events_id_seq TO {role}"))
    try:
        with db.begin() as c:
            c.execute(text(f"SET LOCAL ROLE {role}"))
            c.execute(
                text(
                    "insert into audit_events (ts, firm_id, actor_type, event, detail) "
                    "values (now(), :f, 'system', 'as-app', '{}')"
                ),
                {"f": uuid.uuid4()},
            )
            assert c.execute(text("select count(*) from audit_events")).scalar_one() == 2
        for statement in ("update audit_events set event='x'", "delete from audit_events"):
            with pytest.raises(DBAPIError, match="permission denied"), db.begin() as c:
                c.execute(text(f"SET LOCAL ROLE {role}"))
                c.execute(text(statement))
    finally:
        with db.begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text(f"REVOKE ALL ON audit_events FROM {role}"))
            c.execute(text(f"REVOKE ALL ON SEQUENCE audit_events_id_seq FROM {role}"))
            c.execute(text(f"REVOKE ALL ON SCHEMA public FROM {role}"))
            c.execute(text(f"DROP ROLE {role}"))


def test_events_and_cases_migration_round_trips(db: Engine) -> None:
    """0005 can be undone and redone without touching the earlier tables."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    from tests.conftest import ROOT, TEST_DB_URL

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "app" / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_DB_URL)
    command.downgrade(cfg, "0004")
    try:
        tables = set(inspect(db).get_table_names())
        assert not {"run_events", "cases"} & tables and {"runs", "audit_events"} <= tables
    finally:
        command.upgrade(cfg, "head")
    assert {"run_events", "cases"} <= set(inspect(db).get_table_names())
