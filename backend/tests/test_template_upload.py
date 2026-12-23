from fastapi.testclient import TestClient

from app.core.settings import Settings
from app.core.storage import LocalStorage
from app.repositories.models import NativeTemplate


def test_former_environment_limits_are_ignored(monkeypatch, tmp_path):
    for key in ("TEMPLATE_MAX_BYTES", "NATIVE_PPTX_MAX_BYTES", "PPTX_MAX_UNPACKED_BYTES"):
        monkeypatch.setenv(key, "1")
    settings = Settings(_env_file=None, app_profile="test", database_url="sqlite:///:memory:", data_root=tmp_path)
    assert not {"template_max_bytes", "native_pptx_max_bytes", "pptx_max_unpacked_bytes"}.intersection(type(settings).model_fields)


def test_template_upload_stream_is_not_subject_to_generic_request_size_limit(environment):
    app, settings = environment
    # Large enough to exceed the middleware's ordinary JSON bound. Parsing is
    # queued only; no worker, model or renderer is started by this upload.
    payload = b"PPTX source retained for background processing" + b"x" * (2 * 1024 * 1024)
    with TestClient(app) as client:
        assert client.get("/api/native/config").json()["maxUploadBytes"] is None
        result = client.post("/api/templates?idempotencyKey=unlimited-upload", files={"file": ("lesson.pptx", payload, "application/vnd.openxmlformats-officedocument.presentationml.presentation")})
        assert result.status_code == 202
        assert result.json()["status"] == "queued"
    with app.state.sessions() as db:
        row = db.get(NativeTemplate, "unlimited-upload")
        assert LocalStorage(settings.data_root).path(row.source_key).read_bytes() == payload


def test_unlimited_upload_still_rejects_empty_file(environment):
    app, _ = environment
    with TestClient(app) as client:
        result = client.post("/api/templates?idempotencyKey=empty-upload", files={"file": ("empty.pptx", b"", "application/vnd.openxmlformats-officedocument.presentationml.presentation")})
        assert result.status_code == 422
        assert result.json()["code"] == "pptx_empty"
