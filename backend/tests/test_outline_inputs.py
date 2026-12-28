from contextlib import nullcontext
from hashlib import sha256
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.repositories.models import Material
from app.schemas.generation import GenerationRequest
from app.services.generation import workflow
from app.services.generation.sequence import ordered_native_sequence, resolve_page_count
from app.services.textbooks import catalog
from app.services.textbooks.images import TextbookManifest


def test_text_only_unit_can_queue_outline_and_pin_template_length(environment, tmp_path, monkeypatch):
    app, settings = environment
    settings = settings.model_copy(update={"library_root": tmp_path / "library"})
    root = settings.library_root / "english" / "grade-03" / "upper"
    root.mkdir(parents=True)
    pdf = b"unit source"
    (root / "book.pdf").write_bytes(pdf)
    manifest = TextbookManifest(
        schemaVersion="1", libraryId="demo", kind="textbook-images", title="Garden",
        textbook={"subject": "english", "gradeId": "grade-03", "volumeId": "upper",
                  "publisher": "Publisher", "edition": "2026"},
        source={"pdfFile": "book.pdf", "pdfSha256": sha256(pdf).hexdigest(), "pdfPageCount": 1},
        units=[{"unit": "unit-01", "title": "Plants", "pdfPageStart": 1, "pdfPageEnd": 1}],
        entries=[],
    )
    (root / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
    document = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "A green plant.")])
    monkeypatch.setattr(catalog.pdfplumber, "open", lambda _: nullcontext(document))
    monkeypatch.setattr(workflow, "require_model", lambda _: None)
    monkeypatch.setattr(workflow, "snapshot_template", lambda *_: ({"templateId": "garden"}, 12))
    with app.state.sessions.begin() as db:
        catalog.register_textbook_source(db, manifest, settings)
    with app.state.sessions() as db:
        unit = catalog.textbook_catalog(db, settings)[0].units[0]
        assert unit.available and unit.imageCount == 0 and unit.unavailableReason is None
        request = GenerationRequest(
            idempotencyKey="default-pages", textbook={"libraryId": manifest.version_id, "unit": unit.code}
        )
        job = workflow.create_generation(db, request, settings)
        assert job.request["pageCount"] == 12 and job.request["templateId"] == "garden"
        assert job.request["sourceMode"] == "strict"
        parsed = db.get(Material, job.request["materialIds"][0]).parsed
        assert parsed["textbook"]["images"] == [] and parsed["textbook"]["profile"] is None
        assert parsed["blocks"][0]["text"] == "A green plant."
        assert workflow.create_generation(db, request, settings).id == job.id
        custom = request.model_copy(update={"idempotencyKey": "manual-pages", "pageCount": 6})
        assert workflow.create_generation(db, custom, settings).request["pageCount"] == 6
        (root / "book.pdf").unlink()
        assert not catalog.textbook_catalog(db, settings)[0].units[0].available
        with pytest.raises(AppError, match="教材原件"):
            catalog.prepare_textbook(db, request, settings)


@pytest.mark.parametrize("count", [3, 12, 21, 200])
def test_default_count_preserves_all_template_pages(count):
    slides = [{"pageNumber": i, "slideId": str(i)} for i in range(1, count + 1)]
    roles = ["cover", *(["body"] * (count - 2)), "ending"]
    pages = [
        SimpleNamespace(id=f"slide{i}", slideId=str(i), role=role, slots=[])
        for i, role in enumerate(roles, 1)
    ]
    sequence, omitted = ordered_native_sequence(
        SimpleNamespace(prototypes=pages), {"slides": slides}, None, False, media_planning=True
    )
    assert not omitted
    assert [item.sourcePageNumber for item in sequence] == list(range(1, count + 1))
    assert sequence[-1].pageIndex == count - 1


def test_manual_page_range_includes_original_template_length():
    assert resolve_page_count(3, 3) == 3
    assert resolve_page_count(20, 3) == 20
    assert resolve_page_count(21, 24) == 21
    for count in (3, 21):
        with pytest.raises(AppError) as error:
            resolve_page_count(count, 12)
        assert error.value.code == "page_count"
