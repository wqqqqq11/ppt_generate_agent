import hashlib
from pathlib import Path
from types import SimpleNamespace

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, inspect, select

from app.core.settings import Settings
from app.core.storage import LocalStorage
from app.core.time import now
from app.main import create_app
from app.core.identifiers import fingerprint


def test_existing_deck_and_artifact_survive_accountless_upgrade(tmp_path):
    settings = Settings(
        _env_file=None,
        app_profile="test",
        database_url=f"sqlite:///{tmp_path / 'legacy.db'}",
        data_root=tmp_path / "files",
    )
    app = create_app(settings)
    engine = app.state.engine
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    storage = LocalStorage(settings.data_root)
    document = SimpleNamespace(docId="historical-deck", title="Existing courseware")
    document_data = {"schemaVersion": "0.4.0", "docId": document.docId, "title": document.title}
    image = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"/>'
    asset = SimpleNamespace(id="historical-image", sha256=hashlib.sha256(image).hexdigest(), mediaType="image/svg+xml")
    created_at = now()
    asset_key = f"data/assets/legacy/{asset.id}/original.svg"
    artifact_key = f"data/artifacts/legacy/{document.docId}/1/example/deck.pptx"
    storage.publish(asset_key, image)
    artifact = b"existing artifact"
    artifact_hash = storage.publish(artifact_key, artifact)

    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0001")
        metadata = MetaData()
        metadata.reflect(connection)
        connection.commit()
        with connection.begin():
            rows = {
                "users": dict(
                    id="legacy",
                    email="legacy@example.test",
                    name="Legacy",
                    password="unused",
                    created_at=created_at,
                ),
                "decks": dict(
                    id=document.docId,
                    owner_id="legacy",
                    title=document.title,
                    revision=1,
                    created_at=created_at,
                    updated_at=created_at,
                ),
                "deck_revisions": dict(
                    deck_id=document.docId,
                    revision=1,
                    document=document_data,
                    input_hash=fingerprint(document_data),
                    reason="Original",
                    created_at=created_at,
                ),
                "assets": dict(
                    id=asset.id,
                    owner_id="legacy",
                    storage_key=asset_key,
                    sha256=asset.sha256,
                    media_type=asset.mediaType,
                ),
                "exports": dict(
                    id="example",
                    owner_id="legacy",
                    deck_id=document.docId,
                    revision=1,
                    idempotency_key="first-export",
                    payload_hash=fingerprint(
                        {
                            "deckId": document.docId,
                            "revision": 1,
                            "idempotencyKey": "first-export",
                            "acceptLossy": True,
                        }
                    ),
                    status="succeeded",
                    attempt=1,
                    storage_key=artifact_key,
                    sha256=artifact_hash,
                    created_at=created_at,
                    updated_at=created_at,
                ),
                "outbox_messages": dict(
                    id="example-message", export_id="example", created_at=created_at
                ),
            }
            for name, row in rows.items():
                connection.execute(metadata.tables[name].insert(), row)
        command.upgrade(config, "head")
        inspector = inspect(connection)
        assert not {"users", "login_sessions", "login_attempts"} & set(inspector.get_table_names())
        for name in ("decks", "assets", "exports"):
            assert "owner_id" not in {column["name"] for column in inspector.get_columns(name)}
        assert "uq_exports_deck_idempotency" in {
            constraint["name"] for constraint in inspector.get_unique_constraints("exports")
        }

    # Legacy records remain auditable without retaining their removed APIs.
    with engine.connect() as connection:
        migrated = MetaData()
        migrated.reflect(connection)
        saved = connection.execute(select(migrated.tables["deck_revisions"].c.document)).scalar_one()
        exported = connection.execute(select(migrated.tables["exports"].c.storage_key)).scalar_one()
        assert saved == document_data
        assert exported == artifact_key
        assert connection.execute(select(migrated.tables["outbox_messages"].c.export_id)).scalar_one() == "example"
    with TestClient(app) as client:
        assert client.get(f"/api/assets/{asset.id}").content == image
    assert storage.path(artifact_key).read_bytes() == artifact
    engine.dispose()
