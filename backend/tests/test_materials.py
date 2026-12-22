import io

from docx import Document
from PIL import Image


def test_native_docx_upload_and_partial_review(client, environment):
    app, settings = environment
    source = Document()
    source.add_paragraph("What's your name? My name is Amy.")
    table = source.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Question"
    table.cell(0, 1).text = "Answer"
    table.cell(1, 0).text = "What's your name?"
    table.cell(1, 1).text = "My name is Amy."
    picture = io.BytesIO()
    Image.new("RGB", (32, 32), "green").save(picture, "PNG")
    picture.seek(0)
    source.add_picture(picture)
    output = io.BytesIO()
    source.save(output)
    response = client.post(
        "/api/materials",
        files={
            "file": (
                "lesson.docx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert response.status_code == 201, response.text
    material = response.json()
    assert material["status"] == "needs_review"
    assert material["report"]["blockCount"] == 3
    assert material["blocks"][1]["rows"][1][1] == "My name is Amy."
    image = material["blocks"][2]
    assert image["type"] == "image"
    assert client.get(f"/api/assets/{image['assetId']}").headers["content-type"] == "image/png"
    assert client.get(f"/api/materials/{material['id']}").json() == material
    assert (
        client.post("/api/materials", files={"file": ("broken.docx", b"invalid zip")}).status_code
        == 422
    )


