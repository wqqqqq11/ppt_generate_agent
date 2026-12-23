import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.errors import AppError
from app.core.identifiers import digest, fingerprint
from app.core.storage import LocalStorage
from app.core.time import now
from app.repositories.models import GenerationJob, NativeTemplate
from app.schemas.native_template import NativeBindings, NativeExample, NativePrototype, NativeTarget, ObjectDisposition
from app.services.templates.imports import _checkpoint
from app.services.templates.snapshots import load_snapshot, snapshot_template


def seed_template(app, settings, status="processing"):
    storage = LocalStorage(settings.data_root)
    source_key = "data/native-templates/named/source/original/template.pptx"
    sha = storage.publish(source_key, b"retained original PPTX")
    package_source = "data/native-templates/named/packages/pinned/template.pptx"
    package_bindings = "data/native-templates/named/packages/pinned/bindings.json"
    storage.publish(package_source, b"immutable PPTX")
    storage.publish(package_bindings, b'{"pinned":true}')
    pinned = {"templateId": "named", "sourceKey": package_source, "bindingsKey": package_bindings}
    with app.state.sessions() as db:
        db.add(NativeTemplate(id="named", name="可删除模板", status=status, etag=sha, source_key=source_key, source_sha256=sha, scan={}, bindings=None, active_input=pinned, report={"stage": "binding"}, import_attempt=4, lease_until=now() + timedelta(minutes=5)))
        db.add(GenerationJob(id="existing-job", idempotency_key="existing-job", request_hash="a" * 64, request={}, template_input=pinned, model="not-called", endpoint="https://example.invalid", status="queued", stage="planning"))
        db.commit()
    return storage, source_key, pinned


@pytest.mark.parametrize("status", ["queued", "processing", "enabled", "failed", "cancelled"])
def test_delete_hides_template_and_preserves_pinned_inputs(environment, status):
    app, settings = environment
    storage, original, pinned = seed_template(app, settings, status)
    with TestClient(app) as client:
        assert client.delete("/api/templates/named").status_code == 204
        assert client.delete("/api/templates/named").status_code == 204
        assert client.get("/api/templates").json() == []
        assert client.get("/api/templates?enabled=true").json() == []
        assert client.get("/api/templates/named").status_code == 404
        assert client.get("/api/templates/named/preview/1").status_code == 404
        assert client.post("/api/templates/named/retry").status_code == 404
        assert client.post("/api/templates/named/cancel").status_code == 404
    with app.state.sessions() as db:
        row = db.get(NativeTemplate, "named")
        assert row.status == "deleted" and row.import_attempt == 5
        assert row.lease_until is None and row.dispatched_at is None
        assert row.report["previousStatus"] == status
        job = db.get(GenerationJob, "existing-job")
        assert job.template_input == pinned and job.status == "queued"
        with pytest.raises(AppError) as unavailable:
            snapshot_template(db, settings, "named")
        assert unavailable.value.code == "template_missing"
    assert storage.path(original).read_bytes() == b"retained original PPTX"
    assert storage.path(pinned["sourceKey"]).read_bytes() == b"immutable PPTX"
    assert storage.path(pinned["bindingsKey"]).read_bytes() == b'{"pinned":true}'


def test_late_import_checkpoint_cannot_resurrect_deleted_template(environment):
    app, settings = environment
    seed_template(app, settings)
    with TestClient(app) as client:
        assert client.delete("/api/templates/named").status_code == 204
    assert not _checkpoint(app.state.sessions, "named", 4, status="enabled")
    with app.state.sessions() as db:
        assert db.get(NativeTemplate, "named").status == "deleted"


def test_missing_delete_and_reupload_idempotency(environment):
    app, settings = environment
    seed_template(app, settings)
    with TestClient(app) as client:
        assert client.delete("/api/templates/unknown").status_code == 404
        assert client.delete("/api/templates/named").status_code == 204
        response = client.post("/api/templates?idempotencyKey=named", files={"file": ("template.pptx", b"retained original PPTX", "application/vnd.openxmlformats-officedocument.presentationml.presentation")})
        assert response.status_code == 409 and response.json()["code"] == "template_deleted"


def test_deleted_catalog_does_not_block_loading_valid_pinned_package(environment, monkeypatch):
    app, settings = environment
    storage, _, _ = seed_template(app, settings, "enabled")
    payload = b"pinned package read without invoking a renderer or model"
    obj = {"id": "1", "name": "固定_页背景", "kind": "image", "sha256": "a" * 64, "groupIds": [], "hidden": False, "dynamicSupported": False, "limitations": [], "text": "", "paragraphs": [], "description": "", "exampleImages": [], "animations": []}
    scanned = {"sourceSha256": digest(payload), "slides": [{"slideId": "256", "pageNumber": 1, "objects": [obj], "limitations": [], "transition": {}}]}
    binding = NativeBindings(templateId="named", name="保留的模板包", sourceSha256=digest(payload), prototypes=[NativePrototype(id="ending", name="结束", slideId="256", pageNumber=1, role="ending", enabled=True, activities=["summary"], hiddenContent="keep", objects=[ObjectDisposition(target=NativeTarget(objectId="1", objectSha256="a" * 64), action="keep", name="固定_页背景", semanticHint="页背景", example=NativeExample())])])
    packed = binding.model_dump(mode="json")
    binding_sha = fingerprint(packed)
    pair = fingerprint({"sourceSha256": digest(payload), "bindingsSha256": binding_sha})
    base = f"data/native-templates/named/packages/{pair}"
    storage.publish(f"{base}/template.pptx", payload)
    storage.publish(f"{base}/bindings.json", json.dumps(packed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
    pinned = {"templateId": "named", "sourceKey": f"{base}/template.pptx", "sourceSha256": digest(payload), "bindingsKey": f"{base}/bindings.json", "bindingsSha256": binding_sha, "packageFingerprint": pair}
    with app.state.sessions() as db:
        db.get(NativeTemplate, "named").active_input = pinned
        db.get(GenerationJob, "existing-job").template_input = pinned
        db.commit()
    monkeypatch.setattr("app.services.templates.snapshots.scan", lambda *_: scanned)
    with TestClient(app) as client:
        assert client.delete("/api/templates/named").status_code == 204
    assert load_snapshot(pinned, settings)[1] == binding
