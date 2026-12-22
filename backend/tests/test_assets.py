import hashlib
import io

from PIL import Image

from app.core.storage import LocalStorage
from app.repositories.models import Asset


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
