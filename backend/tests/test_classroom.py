import base64
import hashlib
import io
import json
import zipfile

import pytest
from PIL import Image
from pptx import Presentation
from pydantic import SecretStr, ValidationError

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.generation_schemas import (
    ClassroomDraft,
    ClassroomOutline,
    GenerationRequest,
    LearningVisual,
)
from app.repositories.models import Asset, GenerationJob, Material
from app.services import generation
from app.services.classroom import expanded_presentation
from app.services.exports import build_pptx, render_document


def fixture_images():
    """Independent in-memory images for binding and geometry; no stock asset files."""
    items = {}
    for animal, color in (("monkey", "brown"), ("duck", "yellow"), ("cat", "gray")):
        output = io.BytesIO()
        Image.new("RGB", (64, 64), color).save(output, "PNG")
        payload = output.getvalue()
        items[animal] = {
            "payload": payload,
            "ref": {
                "id": f"fixture_{animal}",
                "sha256": hashlib.sha256(payload).hexdigest(),
                "mediaType": "image/png",
                "source": "isolated binding fixture",
                "license": "test fixture",
                "allowedUses": ["display", "export"],
            },
        }
    return items


def fixture_material():
    blocks = [
        {
            "id": f"classroom-{animal}",
            "type": "image",
            "text": "",
            "location": animal,
            "assetId": item["ref"]["id"],
            "sha256": item["ref"]["sha256"],
            "mediaType": "image/png",
        }
        for animal, item in fixture_images().items()
    ]
    parsed = {
        "blocks": blocks,
        "report": {
            "parserVersion": "fixture",
            "blockCount": len(blocks),
            "textLength": 0,
            "issues": [],
        },
    }
    return Material(
        id="classroom-images",
        filename="classroom-fixture.docx",
        status="ready",
        storage_key="data/materials/classroom-images/fixture.json",
        sha256=hashlib.sha256(json.dumps(parsed).encode()).hexdigest(),
        parsed=parsed,
    )


def fixture_render_assets():
    return {
        item["ref"]["id"]: "data:image/png;base64," + base64.b64encode(item["payload"]).decode()
        for item in fixture_images().values()
    }


@pytest.fixture
def classroom_fixture():
    kinds = ["cover", "observe", "model", "summary"]
    headings = ["Animal friends", "Look and guess", "Look and say", "What can you say?"]
    actions = ["认识动物主题", "看图猜出动物并表达", "模仿鸭子的目标句", "回顾核心问答"]
    outline = ClassroomOutline.model_validate(
        {
            "title": "Animal friends",
            "topic": "What kind of animal is this?",
            "subject": "英语",
            "grade": "小学三年级",
            "objectives": [
                {
                    "description": "Ask and name an animal.",
                    "assessment": "Name the animal in a new picture.",
                }
            ],
            "stages": [
                {
                    "name": "Observe and model",
                    "activities": ["Observe and name an animal."],
                    "assessment": "Name the shown animal.",
                },
                {
                    "name": "Practise and review",
                    "activities": ["Ask a partner."],
                    "assessment": "Complete a new exchange.",
                },
            ],
            "pages": [
                {
                    "title": h,
                    "kind": k,
                    "stageIndex": 0 if i < 2 else 1,
                    "summary": a,
                    "studentAction": a,
                    "activityType": kind,
                }
                for i, (h, k, a, kind) in enumerate(
                    zip(
                        headings,
                        ["cover", "scene", "teaching", "summary"],
                        actions,
                        kinds,
                        strict=True,
                    )
                )
            ],
        }
    )
    draft = ClassroomDraft.model_validate(
        {
            "pages": [
                {
                    "heading": headings[0],
                    "activity": {"kind": "cover", "prompt": "Let's meet our animal friends!"},
                },
                {
                    "heading": headings[1],
                    "activity": {
                        "kind": "observe",
                        "prompt": "What kind of animal is this?",
                        "responseFrame": "It's a ____.",
                        "answer": ["It's a monkey."],
                        "materials": [
                            {
                                "subject": "monkey",
                                "imageBlockId": "classroom-monkey",
                                "query": "a monkey",
                                "label": "",
                            }
                        ],
                    },
                },
                {
                    "heading": headings[2],
                    "activity": {
                        "kind": "model",
                        "prompt": "Look, listen and say.",
                        "content": ["It's a duck."],
                        "materials": [
                            {
                                "subject": "duck",
                                "imageBlockId": "classroom-duck",
                                "query": "a duck",
                                "label": "duck",
                            }
                        ],
                    },
                },
                {
                    "heading": headings[3],
                    "activity": {
                        "kind": "summary",
                        "prompt": "Ask and answer.",
                        "content": ["What kind of animal is this?", "It's a ..."],
                    },
                },
            ]
        }
    )
    return outline, draft


def make_document(fixture, asset_choices=None):
    outline, draft = fixture
    return generation.build_document(
        GenerationJob(id="classroom-fixture", model="offline"),
        GenerationRequest(
            idempotencyKey="classroom-fixture", prompt="生成小学三年级动物问答课件", pageCount=4
        ),
        outline,
        draft,
        [fixture_material()],
        asset_choices=asset_choices,
    )


def test_classroom_question_then_answer_and_no_notes(classroom_fixture, environment):
    _, settings = environment
    document = make_document(classroom_fixture)
    assert all(page.notes == "" for page in document.pages)
    assert document.pages[1].classroom.activity == "observe"
    assert next(e for e in document.pages[1].elements if e.type == "image").alt == "monkey"
    assert next(e for e in document.pages[2].elements if e.type == "image").alt == "duck"
    assert (
        next(e for e in document.pages[1].elements if e.id.endswith("_answer")).visibility
        == "answer"
    )
    # Validate the actual dimensions of both question and hidden answer text.
    render_document(document, fixture_render_assets(), settings)
    expanded, mapping = expanded_presentation(document)
    assert len(expanded.pages) == 5
    assert mapping[1]["phase"] == "question" and mapping[2]["phase"] == "answer"
    question = " ".join(
        r.text
        for e in expanded.pages[1].elements
        if e.type == "text"
        for b in e.blocks
        for r in b.runs
    )
    revealed = " ".join(
        r.text
        for e in expanded.pages[2].elements
        if e.type == "text"
        for b in e.blocks
        for r in b.runs
    )
    assert "It's a monkey." not in question and "It's a ____." in question
    assert "It's a monkey." in revealed and "It's a ____." not in revealed
    snapshot, rasters = render_document(expanded, fixture_render_assets(), settings)
    payload, _ = build_pptx(expanded, snapshot, rasters)
    deck = Presentation(io.BytesIO(payload))
    assert len(deck.slides) == 5
    assert "It's a monkey." not in " ".join(
        s.text for s in deck.slides[1].shapes if s.has_text_frame
    )
    assert "It's a monkey." in " ".join(s.text for s in deck.slides[2].shapes if s.has_text_frame)
    assert not any(
        name.startswith("ppt/notesSlides/")
        for name in zipfile.ZipFile(io.BytesIO(payload)).namelist()
    )
    again, _ = expanded_presentation(document)
    assert again.model_dump() == expanded.model_dump()


def test_bad_teacher_script_and_mixed_referents_are_rejected(classroom_fixture):
    outline, draft = classroom_fixture
    for content in [
        ["T: What is this? S: It's a monkey."],
        ["It's a monkey.", "It's a duck."],
        ["It's a monkey."],
    ]:
        invalid = draft.model_copy(deep=True)
        invalid.pages[1].activity.content = content
        with pytest.raises(AppError) as error:
            make_document((outline, invalid))
        assert error.value.code == "draft_invalid"
    schema = ClassroomDraft.model_json_schema()
    assert "notes" not in str(schema)
    mixed = draft.model_copy(deep=True)
    mixed.pages[2].activity.content = ["It's a monkey.", "It's a duck."]
    with pytest.raises(AppError) as error:
        make_document((outline, mixed))
    assert "其他动物" in error.value.message
    payload = draft.model_dump(mode="json")
    payload["pages"][0]["notes"] = "教师组织台词"
    with pytest.raises(ValidationError):
        ClassroomDraft.model_validate(payload)


@pytest.mark.parametrize(
    "visual",
    [
        LearningVisual(subject="elephant", query="duck"),
        LearningVisual(subject="elephant", assetKey="invented-key"),
        LearningVisual(subject="elephant", imageBlockId="unavailable-block"),
        LearningVisual(subject="cat and duck"),
    ],
)
def test_unmatched_image_keeps_text_and_answer_on_the_page(classroom_fixture, visual):
    outline, draft = classroom_fixture
    activity = draft.pages[1].activity
    activity.materials = [visual]
    activity.answer = ["It's an elephant."]
    document = make_document((outline, draft))
    page = document.pages[1]
    assert page.layoutId == "lesson-board"
    assert page.classroom.materialSubjects == []
    assert all(element.type != "image" for element in page.elements)
    assert [
        run.text
        for element in page.elements
        if element.type == "text" and element.visibility == "answer"
        for block in element.blocks
        for run in block.runs
    ] == activity.answer
    assert len(document.pages) == len(outline.pages)


@pytest.mark.parametrize("remaining", [1, 2])
def test_partly_matched_gallery_reflows_surviving_images_and_labels(classroom_fixture, remaining):
    outline, draft = classroom_fixture
    activity = draft.pages[1].activity
    kept = [
        LearningVisual(subject=animal, imageBlockId=f"classroom-{animal}", label=animal)
        for animal in ("cat", "duck")[:remaining]
    ]
    activity.materials = [LearningVisual(subject="elephant", label="elephant"), *kept]
    activity.answer = []
    document = make_document((outline, draft))
    page = document.pages[1]
    assert page.layoutId == {1: "lesson-focus", 2: "lesson-gallery"}[remaining]
    assert page.classroom.materialSubjects == [visual.subject for visual in kept]
    assert [element.slotId for element in page.elements if element.type == "image"] == [
        f"visual{index}" for index in range(1, remaining + 1)
    ]
    assert [
        element.blocks[0].runs[0].text
        for element in page.elements
        if element.type == "text" and element.slotId and element.slotId.startswith("label")
    ] == [visual.label for visual in kept]


@pytest.mark.parametrize("missing_image", [False, True])
def test_generation_worker_uses_new_contract_without_model_calls(
    client, environment, classroom_fixture, monkeypatch, missing_image, application_logs
):
    app, settings = environment
    outline, draft = classroom_fixture
    settings.llm_api_key = SecretStr("offline-key")
    settings.llm_base_url = "https://offline.example.test/v1"
    settings.llm_model = "offline-fixture"
    calls = []
    if missing_image:
        draft.pages[1].activity.materials[0].imageBlockId = "unavailable-block"

    def generated(config, contract, *args, **kwargs):
        calls.append(contract)
        if contract is ClassroomDraft:
            blocks = args[1]["materials"][0]["blocks"]
            assert any(
                block["id"] == "classroom-monkey" and block["type"] == "image" for block in blocks
            )
        return outline if contract is ClassroomOutline else draft

    material = fixture_material()
    storage = LocalStorage(settings.data_root)
    with app.state.sessions() as db:
        for item in fixture_images().values():
            ref = item["ref"]
            key = f"data/assets/materials/{material.id}/{ref['id']}.png"
            storage.publish(key, item["payload"])
            db.add(
                Asset(
                    id=ref["id"], storage_key=key, sha256=ref["sha256"], media_type=ref["mediaType"]
                )
            )
        storage.publish(material.storage_key, json.dumps(material.parsed).encode())
        db.add(material)
        db.commit()

    monkeypatch.setattr(generation, "generate_json", generated)
    job = client.post(
        "/api/generations",
        json={
            "idempotencyKey": "classroom-worker",
            "materialIds": [material.id],
            "prompt": "生成小学三年级动物英语课堂课件",
            "pageCount": 4,
        },
    ).json()
    assert generation.run_generation(job["id"], settings, app.state.sessions)
    planned = client.get(f"/api/generations/{job['id']}").json()
    client.post(f"/api/generations/{job['id']}/confirm", json={"planHash": planned["planHash"]})
    assert generation.run_generation(job["id"], settings, app.state.sessions)
    result = client.get(f"/api/generations/{job['id']}").json()
    assert result["status"] == "succeeded"
    assert calls == [ClassroomOutline, ClassroomDraft]
    stored = client.get(f"/api/decks/{result['deckId']}").json()
    assert all(page["notes"] == "" for page in stored["pages"])
    assert result["report"]["promptVersion"] == generation.PROMPT_VERSION
    page = stored["pages"][1]
    images = [element["assetId"] for element in page["elements"] if element["type"] == "image"]
    if missing_image:
        assert not images and page["layoutId"] == "lesson-board"
        assert "illustration_skipped page_id=p2" in application_logs.text
        assert "content_repair_requested" not in application_logs.text
    else:
        expected = fixture_images()["monkey"]["ref"]["id"]
        assert images == [expected]


def test_subject_text_does_not_implicitly_bind_a_material_image(classroom_fixture):
    outline, draft = classroom_fixture
    draft.pages[1].activity.materials = [LearningVisual(subject="cat", query="cat")]
    draft.pages[1].activity.answer = ["It's a cat."]
    document = make_document((outline, draft))
    assert document.pages[1].layoutId == "lesson-board"
    assert not any(element.type == "image" for element in document.pages[1].elements)


def test_retrieved_image_binds_only_from_explicit_choices(classroom_fixture):
    outline, draft = classroom_fixture
    ref = fixture_images()["cat"]["ref"]
    draft.pages[1].activity.materials = [LearningVisual(subject="小猫 cat", assetKey=ref["id"])]
    draft.pages[1].activity.answer = ["It's a cat."]
    document = make_document((outline, draft), asset_choices={ref["id"]: ref})
    assert (
        next(element.assetId for element in document.pages[1].elements if element.type == "image")
        == ref["id"]
    )
    unmatched = make_document((outline, draft), asset_choices={})
    assert not any(element.type == "image" for element in unmatched.pages[1].elements)


def test_material_image_binding_still_checks_label_and_answer(classroom_fixture):
    outline, draft = classroom_fixture
    draft.pages[2].activity.materials = [
        LearningVisual(subject="cat", imageBlockId="classroom-cat", label="cat")
    ]
    draft.pages[2].activity.content = ["It's a cat."]
    assert make_document((outline, draft))
    draft.pages[2].activity.content = ["It's a duck."]
    with pytest.raises(AppError) as error:
        make_document((outline, draft))
    assert error.value.code == "draft_invalid"


def test_visual_cannot_mix_retrieved_and_material_sources():
    with pytest.raises(ValidationError):
        LearningVisual(subject="cat", assetKey="retrieved-cat", imageBlockId="classroom-cat")
