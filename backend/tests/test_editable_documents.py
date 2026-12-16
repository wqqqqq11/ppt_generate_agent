import hashlib
import io

from PIL import Image
from pptx import Presentation

from app.core.storage import LocalStorage
from app.repositories.models import Asset
from app.services.exports import run_export


def submit(client, doc, operations):
    return client.post(
        f"/api/decks/{doc['docId']}/commands",
        json={
            "baseRevision": doc["revision"],
            "idempotencyKey": f"edit-{doc['revision']}",
            "reason": "画布编辑验证",
            "operations": operations,
        },
    )


def test_geometry_crop_library_and_native_export(client, doc, environment):
    app, settings = environment
    image = io.BytesIO()
    Image.new("RGB", (64, 64), "green").save(image, "PNG")
    uploaded = client.post(
        "/api/images", files={"file": ("fixture.png", image.getvalue(), "image/png")}
    )
    assert uploaded.status_code == 201, uploaded.text
    asset = client.get("/api/asset-library").json()[0]["asset"]
    assert client.get(f"/api/assets/{asset['id']}").status_code == 200
    image_id = "manual_image"
    response = submit(
        client,
        doc,
        [
            {
                "op": "insertElement",
                "pageId": doc["pages"][1]["id"],
                "element": {
                    "id": image_id,
                    "type": "image",
                    "role": "image",
                    "assetId": asset["id"],
                    "alt": "课堂插图",
                    "frameOverride": {"x": 860, "y": 320, "w": 260, "h": 220},
                },
            },
            {
                "op": "setImageCrop",
                "elementId": image_id,
                "crop": {"x": 0.1, "y": 0.1, "w": 0.8, "h": 0.8},
            },
        ],
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["schemaVersion"] == "0.3.0"
    image = saved["pages"][1]["elements"][-1]
    assert image["crop"]["x"] == 0.1 and "crop" in image["aiProtectedFields"]
    assert client.get(f"/api/decks/{doc['docId']}").json() == saved
    job_id = client.post(
        f"/api/decks/{doc['docId']}/exports",
        json={
            "revision": saved["revision"],
            "idempotencyKey": "edited-export",
            "acceptLossy": True,
        },
    ).json()["id"]
    assert run_export(job_id, settings, app.state.sessions)
    payload = client.get(f"/api/exports/{job_id}/download").content
    deck = Presentation(io.BytesIO(payload))
    shape = next(s for s in deck.slides[1].shapes if s.name == image_id)
    assert shape.left == 860 * 9525 and shape.width == 260 * 9525
    assert Image.open(io.BytesIO(shape.image.blob)).convert("RGBA").getpixel((0, 0))[3] == 0


def test_edits_are_atomic_and_locked_objects_are_protected(client, doc):
    element = doc["pages"][0]["elements"][0]
    locked = submit(
        client, doc, [{"op": "setElementProtection", "elementId": element["id"], "locked": True}]
    ).json()
    response = submit(
        client,
        locked,
        [
            {"op": "renameDeck", "title": "不得提交"},
            {
                "op": "setFrameOverride",
                "elementId": element["id"],
                "frame": {"x": 10, "y": 10, "w": 500, "h": 100},
            },
        ],
    )
    assert response.status_code == 409
    assert client.get(f"/api/decks/{doc['docId']}").json()["title"] == doc["title"]
    response = submit(
        client,
        locked,
        [
            {"op": "setElementProtection", "elementId": element["id"], "locked": False},
            {"op": "setVisualOverride", "elementId": element["id"], "visual": {"fontSizePt": 20}},
        ],
    )
    assert response.status_code == 422
    assert client.get(f"/api/decks/{doc['docId']}").json()["pages"][0]["elements"][0]["locked"]


def test_image_upload_normalizes_and_rejects_active_content(client):
    assert (
        client.post(
            "/api/images", files={"file": ("bad.svg", b'<svg onload="alert(1)"/>', "image/svg+xml")}
        ).status_code
        == 422
    )
    output = io.BytesIO()
    Image.new("RGB", (100, 80), "#166b5c").save(output, format="JPEG")
    response = client.post(
        "/api/images", files={"file": ("photo.jpg", output.getvalue(), "image/jpeg")}
    )
    assert response.status_code == 201, response.text
    ref = response.json()["asset"]
    assert ref["mediaType"] == "image/png"
    assert Image.open(io.BytesIO(client.get(f"/api/assets/{ref['id']}").content)).size == (100, 80)


def test_image_library_is_backed_by_registered_uploads(client):
    assert client.get("/api/asset-library").json() == []
    image = io.BytesIO()
    Image.new("RGB", (32, 32), "blue").save(image, "PNG")
    response = client.post(
        "/api/images", files={"file": ("fixture.png", image.getvalue(), "image/png")}
    )
    assert response.status_code == 201, response.text
    ref = response.json()["asset"]
    assert [entry["asset"]["id"] for entry in client.get("/api/asset-library").json()] == [
        ref["id"]
    ]
    stored = client.get(f"/api/assets/{ref['id']}")
    assert stored.status_code == 200
    assert hashlib.sha256(stored.content).hexdigest() == ref["sha256"]


def test_registered_vector_remains_readable_from_managed_storage(client, environment):
    app, settings = environment
    payload = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect width="32" height="32" fill="green"/></svg>'
    key = "data/assets/workspace/historical-vector/original.svg"
    digest = LocalStorage(settings.data_root).publish(key, payload)
    with app.state.sessions() as db:
        db.add(
            Asset(
                id="historical-vector", storage_key=key, sha256=digest, media_type="image/svg+xml"
            )
        )
        db.commit()
    response = client.get("/api/assets/historical-vector")
    assert response.status_code == 200
    assert response.content == payload
    assert hashlib.sha256(response.content).hexdigest() == digest
    assert client.get("/api/asset-library").json() == []
