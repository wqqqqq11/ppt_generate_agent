"""Opt-in real PostgreSQL migration and concurrent-commit checks; unique temporary schema."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, inspect, select, text

from app.core.errors import AppError
from app.core.settings import Settings
from app.core.storage import LocalStorage
from app.repositories.database import make_sessions
from app.repositories.models import Revision
from app.schemas import CommandRequest
from app.services.documents import commit_command, create_sample, new_id


@pytest.fixture
def postgres(tmp_path):
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip(
            "TEST_POSTGRES_URL not configured; production database is never used implicitly"
        )
    schema = "ppt_test_" + new_id()
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    try:
        with engine.begin() as connection:
            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            inspector = inspect(connection)
            assert not {"users", "login_sessions", "login_attempts"} & set(
                inspector.get_table_names()
            )
            for name in ("decks", "assets", "exports"):
                assert "owner_id" not in {column["name"] for column in inspector.get_columns(name)}
        sessions = make_sessions(engine)
        settings = Settings(
            _env_file=None, app_profile="test", database_url=url, data_root=tmp_path
        )
        with sessions() as db:
            doc = create_sample(db, "initial", LocalStorage(tmp_path), settings)
        yield sessions, doc
    finally:
        engine.dispose()
        assert schema.startswith("ppt_test_") and schema[9:].isalnum()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_migration_and_concurrent_revision(postgres):
    sessions, doc = postgres

    def writer(index):
        with sessions() as db:
            try:
                result = commit_command(
                    db,
                    doc.docId,
                    CommandRequest(
                        baseRevision=1,
                        idempotencyKey=f"writer-{index}",
                        reason="Concurrent test",
                        operations=[{"op": "renameDeck", "title": f"Writer {index}"}],
                    ),
                )
                return result.revision
            except AppError as error:
                return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(writer, [1, 2]))
    assert sorted(map(str, results)) == ["2", "revision_conflict"]
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Revision)) == 2
