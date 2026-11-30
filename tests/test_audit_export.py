import importlib.util
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

import app.core.config
from app.logstore import legacy
from app.logstore.maintenance import Maintenance
from app.logstore.query import LogFilter
from app.logstore.reader import Budget, LogReader, full
from app.logstore.sections import Kind

MIGRATION = app.core.config.PROJECT_ROOT / "alembic" / "versions" / "0006_export_audit_logs.py"
ACTOR = uuid.uuid4()
START = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def migration(settings, monkeypatch):
    monkeypatch.setattr(app.core.config, "get_settings", lambda: settings)
    spec = importlib.util.spec_from_file_location("audit_export_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def engine(migration, tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
        connection.execute(sa.insert(sa.table("users", sa.column("id", sa.Uuid()))), [{"id": ACTOR}])
    run(engine, migration.downgrade)
    return engine


def run(engine, step):
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        step()


def seed(engine, migration, count=2300):
    actions = ("auth.login", "user.updated", "ollama.offline", "model.loaded", "unknown.thing")
    rows = [
        {
            "id": i + 1,
            "ts": START + timedelta(seconds=i // 3),
            "actor_id": ACTOR if i % 2 else None,
            "action": actions[i % len(actions)],
            "target_type": "user" if i % 4 else None,
            "target_id": str(i) if i % 4 else None,
            "details": {"password": "kept verbatim", "n": i, "description": "ü" * (i % 5), "none": None},
            "client_ip": "10.0.0.1" if i % 3 else None,
        }
        for i in range(count)
    ]
    with engine.begin() as connection:
        connection.execute(sa.insert(migration.audit_logs), rows)
    return rows


def table(engine, migration):
    with engine.connect() as connection:
        query = sa.select(migration.audit_logs).order_by(migration.audit_logs.c.id)
        return [dict(r) for r in connection.execute(query).mappings()]


def has_table(engine):
    return sa.inspect(engine).has_table("audit_logs")


def exported(settings):
    return {row["id"]: row for row in legacy.read_rows(settings.log_dir)}


def test_empty_table_is_dropped_without_files(settings, engine, migration):
    run(engine, migration.upgrade)
    assert not has_table(engine) and exported(settings) == {}


def test_every_row_and_field_is_exported_searchable_and_restorable(settings, engine, migration, capsys):
    seed(engine, migration)
    before = table(engine, migration)
    run(engine, migration.upgrade)
    assert not has_table(engine) and "exported 2300 audit rows" in capsys.readouterr().out
    assert len(exported(settings)) == 2300
    assert not (settings.log_dir / legacy.STAGING).exists()
    reader = LogReader(settings.log_dir)
    flt = LogFilter.build(kinds=[Kind.AUDIT], query="details.n:7")
    entry = reader.search(flt, limit=5, budget=Budget(), project=full).items[0]
    assert entry["details"]["password"] == "kept verbatim" and entry["section"] == "ollama"
    assert reader.get(entry["id"])["legacy_id"] == 8
    items, cursor = [], None
    while True:
        page = reader.search(LogFilter.build(), limit=200, cursor=cursor, budget=Budget())
        items += page.items
        if not (cursor := page.next_cursor):
            break
    assert len({i["id"] for i in items}) == 2300
    run(engine, migration.downgrade)
    assert table(engine, migration) == before


def test_failed_verification_keeps_the_table(settings, engine, migration, monkeypatch):
    seed(engine, migration, 20)
    real = legacy._line
    monkeypatch.setattr(legacy, "_line", lambda row, ts: real({**row, "client_ip": "tampered"}, ts))
    with pytest.raises(legacy.LegacyExportError):
        run(engine, migration.upgrade)
    assert len(table(engine, migration)) == 20 and exported(settings) == {}


def test_oversized_row_aborts_instead_of_truncating(settings, engine, migration):
    seed(engine, migration, 1)
    with engine.begin() as connection:
        connection.execute(sa.update(migration.audit_logs).values(details={"blob": "x" * 400_000}))
    with pytest.raises(legacy.LegacyExportError, match="larger"):
        run(engine, migration.upgrade)
    assert has_table(engine)


def test_interrupted_run_can_be_repeated(settings, engine, migration, monkeypatch):
    seed(engine, migration, 50)
    real = legacy._publish

    def publish_then_crash(staging, root):
        real(staging, root)
        raise OSError("crash before commit")

    monkeypatch.setattr(legacy, "_publish", publish_then_crash)
    with pytest.raises(OSError, match="crash"):
        run(engine, migration.upgrade)
    assert has_table(engine)
    monkeypatch.setattr(legacy, "_publish", real)
    run(engine, migration.upgrade)
    assert len(exported(settings)) == 50 and not has_table(engine)


def test_a_smaller_table_never_replaces_a_larger_export(settings, engine, migration):
    seed(engine, migration, 30)
    run(engine, migration.upgrade)
    run(engine, migration.downgrade)
    with engine.begin() as connection:
        connection.execute(sa.delete(migration.audit_logs).where(migration.audit_logs.c.id > 10))
    with pytest.raises(legacy.LegacyExportError, match="20 rows"):
        run(engine, migration.upgrade)
    assert len(exported(settings)) == 30 and len(table(engine, migration)) == 10


def test_retention_applies_to_exported_rows(settings, engine, migration):
    seed(engine, migration, 10)
    run(engine, migration.upgrade)
    Maintenance(settings.log_dir, dict.fromkeys(Kind, 365)).run_once(START + timedelta(days=100))
    assert len(exported(settings)) == 10
    Maintenance(settings.log_dir, dict.fromkeys(Kind, 365)).run_once(START + timedelta(days=500))
    assert exported(settings) == {}


def test_offline_sql_refuses_to_drop_a_non_empty_table(migration):
    buffer = io.StringIO()
    context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buffer})
    with Operations.context(context):
        migration.upgrade()
    sql = buffer.getvalue()
    assert "RAISE EXCEPTION" in sql and sql.index("RAISE EXCEPTION") < sql.index("DROP TABLE audit_logs")
