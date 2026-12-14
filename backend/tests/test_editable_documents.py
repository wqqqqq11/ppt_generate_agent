import io

from PIL import Image
from pptx import Presentation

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
    assert saved["schemaVersion"] == "0.2.0"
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
