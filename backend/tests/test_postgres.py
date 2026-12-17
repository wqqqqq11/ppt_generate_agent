"""Opt-in real PostgreSQL migration and concurrent-commit checks; unique temporary schema."""

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from PIL import Image
from sqlalchemy import create_engine, func, inspect, select, text

from app.core.errors import AppError
from app.core.settings import Settings
from app.core.storage import LocalStorage
from app.repositories.database import make_sessions
from app.repositories.models import Revision
from app.schemas.document import CommandRequest
from app.services.documents import commit_command, create_sample, new_id
from app.services.textbook_images import TextbookManifest, import_images, search_images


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
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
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


def test_textbook_import_reuses_vectors_and_search_is_unit_scoped(postgres, tmp_path):
    sessions, _ = postgres
    root = tmp_path / "library"
    storage = LocalStorage(tmp_path / "data")
    for unit in ("unit-01", "unit-02"):
        (root / unit).mkdir(parents=True)

    def entry(name, unit, page, color):
        relative = f"{unit}/{name}.png"
        path = root / relative
        Image.new("RGB", (12, 12), color).save(path)
        return {
            "id": name,
            "path": relative,
            "unit": unit,
            "pdfPage": page,
            "printedPage": page,
            "kind": "image",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }

    red = entry("a-red", "unit-01", 1, "red")
    green = entry("b-green", "unit-01", 1, "green")
    duplicate = entry("c-duplicate", "unit-01", 1, "red")
    other_unit = entry("d-other", "unit-02", 2, "red")
    manifest_data = {
        "schemaVersion": "1",
        "libraryId": "test-book",
        "kind": "textbook-images",
        "title": "Test book",
        "textbook": {
            "publisher": "Test publisher",
            "edition": "Test edition",
            "subject": "english",
            "gradeId": "grade-03",
            "volumeId": "upper",
        },
        "source": {"pdfFile": "test.pdf", "pdfSha256": "f" * 64, "pdfPageCount": 2},
        "units": [
            {"unit": "unit-01", "title": "One", "pdfPageStart": 1, "pdfPageEnd": 1},
            {"unit": "unit-02", "title": "Two", "pdfPageStart": 2, "pdfPageEnd": 2},
        ],
        "entries": [red, green, duplicate, other_unit],
    }

    class TestEmbedder:
        profile = "a" * 64
        model_id = "test-vectors"

        def embed_image(self, image):
            r, g, _ = image.getpixel((0, 0))
            return [float(r), float(g)] + [0.0] * 1022

        def embed_text(self, _query):
            return [1.0] + [0.0] * 1023

    embedder = TestEmbedder()

    def run_import(manifest, unit=None):
        with sessions.begin() as db:
            return import_images(
                db, storage, root, manifest, embedder, unit=unit, max_bytes=100_000
            )

    manifest = TextbookManifest.model_validate(manifest_data)
    first = run_import(manifest)
    assert (first.encoded, first.reused) == (2, 2)
    second = run_import(manifest)
    assert (second.encoded, second.reused) == (0, 4)
    with sessions() as db:
        found = search_images(db, first.library_id, "unit-01", "red", embedder)
        other = search_images(db, first.library_id, "unit-02", "red", embedder)
        assert [row.source_path for row in found] == [red["path"], green["path"]]
        assert [row.source_path for row in other] == [other_unit["path"]]
        assert other[0].asset_id == found[0].asset_id
        assert storage.path(found[0].storage_key).is_file()

    manifest_data["entries"] = [{**red, "printedPage": 9}, duplicate, other_unit]
    changed = run_import(TextbookManifest.model_validate(manifest_data), "unit-01")
    assert (changed.encoded, changed.reused, changed.removed_locations) == (0, 2, 1)
    with sessions() as db:
        found = search_images(db, first.library_id, "unit-01", "red", embedder)
        assert len(found) == 1 and found[0].printed_page == 9
        assert len(search_images(db, first.library_id, "unit-02", "red", embedder)) == 1
