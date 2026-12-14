import io
import zipfile

import pytest
from pptx import Presentation
from pydantic import SecretStr, ValidationError

from app.core.errors import AppError
from app.generation_schemas import (
    ClassroomDraft,
    ClassroomOutline,
    GenerationRequest,
    LearningVisual,
)
from app.repositories.models import GenerationJob
from app.services import generation
from app.services.asset_library import builtin_library
from app.services.classroom import expanded_presentation, match_subject
from app.services.exports import build_pptx, render_document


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
                    "durationMin": 20,
                    "activities": ["Observe and name an animal."],
                    "assessment": "Name the shown animal.",
                },
                {
                    "name": "Practise and review",
                    "durationMin": 20,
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
                                "assetKey": "monkey",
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
                                "assetKey": "duck",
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


def make_document(fixture):
    outline, draft = fixture
    return generation.build_document(
        GenerationJob(id="classroom-fixture", model="offline"),
        GenerationRequest(
            idempotencyKey="classroom-fixture", prompt="生成小学三年级动物问答课件", pageCount=4
        ),
        outline,
        draft,
        [],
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
    render_document(document, {}, settings)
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
    snapshot, rasters = render_document(expanded, {}, settings)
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
    kept = [LearningVisual(subject=animal, label=animal) for animal in ("cat", "duck")[:remaining]]
    activity.materials = [LearningVisual(subject="elephant", label="elephant"), *kept]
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
        draft.pages[1].activity.materials[0].assetKey = "unavailable-key"

    def generated(config, contract, *args, **kwargs):
        calls.append(contract)
        if contract is ClassroomDraft:
            catalog = args[1]["assetCatalog"]
            assert len({item["key"] for item in catalog}) == len(catalog)
            assert any(item["key"] == "cat" and item["keywords"] for item in catalog)
        return outline if contract is ClassroomOutline else draft

    monkeypatch.setattr(generation, "generate_json", generated)
    job = client.post(
        "/api/generations",
        json={
            "idempotencyKey": "classroom-worker",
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
    assert result["report"]["promptVersion"] == "classroom-v3"
    page = stored["pages"][1]
    images = [element["assetId"] for element in page["elements"] if element["type"] == "image"]
    if missing_image:
        assert not images and page["layoutId"] == "lesson-board"
        assert "illustration_skipped page_id=p2" in application_logs.text
        assert "content_repair_requested" not in application_logs.text
    else:
        expected = next(item for item in builtin_library() if item["key"] == "monkey")["asset"].id
        assert images == [expected]


@pytest.mark.parametrize(
    "subject",
    [
        "小猫（家猫）",
        "小猫(家猫)",
        "cat (domestic cat)",
        " CAT（家猫） ",
        "ＣＡＴ（ｄｏｍｅｓｔｉｃ　ｃａｔ）",
        "a cat",
        "小猫 (cat)",
        "cat（小猫（家猫））",
        "家猫",
        "小猫 cat",
        "cat 小猫",
        "小猫cat",
        "cat小猫",
        "CAT / 小猫",
        "小猫，cat",
        "小猫 cat（家猫）",
        "cat / cats / 小猫",
    ],
)
def test_equivalent_subject_annotations_match_cat(subject):
    matched = match_subject(LearningVisual(subject=subject))
    assert matched is not None and matched["key"] == "cat"


@pytest.mark.parametrize(
    "subject,key",
    [
        ("小狗 dog", "dog"),
        ("a duck / 小鸭子", "duck"),
        ("MONKEY（小猴）", "monkey"),
        ("小猪pig", "pig"),
        ("小熊 bear", "bear"),
    ],
)
def test_legacy_bilingual_retrieval_works_for_all_animal_assets(subject, key):
    matched = match_subject(LearningVisual(subject=subject, query="cat", label="cat"))
    assert matched is not None and matched["key"] == key


def test_ambiguous_legacy_scene_does_not_choose_by_catalog_order():
    assert match_subject(LearningVisual(subject="greeting classroom")) is None


@pytest.mark.parametrize(
    "subject",
    [
        "熊（北极熊）",
        "bear (polar bear)",
        "熊猫",
        "panda bear",
        "猫（老虎）",
        "cat (tiger)",
        "cat (dog)",
        "小猫（野猫）",
        "野猫",
        "not a cat",
        "catfish",
        "cat (domestic cat",
        "cat)(",
        "cat()",
    ],
)
def test_annotations_do_not_discard_different_species_or_invalid_syntax(subject):
    assert match_subject(LearningVisual(subject=subject, query="cat")) is None


def test_cat_synonym_on_first_page_compiles_to_existing_asset(classroom_fixture):
    outline, draft = classroom_fixture
    draft.pages[0].activity.materials = [LearningVisual(subject="小猫（家猫）")]
    document = make_document((outline, draft))
    expected = next(item["asset"].id for item in builtin_library() if item["key"] == "cat")
    assert next(e.assetId for e in document.pages[0].elements if e.type == "image") == expected


@pytest.mark.parametrize(
    ("subject", "key"),
    [
        ("小猫 cat", "cat"),
        ("一只可爱的小猫", "cat"),
        ("a friendly pet with whiskers", "cat"),
        ("同学第一次见面时互相介绍自己", "greeting"),
        ("在教室里一起完成任务", "classroom"),
    ],
)
def test_model_selects_catalog_by_meaning_without_subject_name_equality(
    subject, key, application_logs
):
    matched = match_subject(LearningVisual(subject=subject, assetKey=key))
    assert matched["key"] == key
    assert f"method=model_catalog asset_key={key}" in application_logs.text


@pytest.mark.parametrize("subject,key", [("cat", "dog"), ("elephant", "invented-key")])
def test_invalid_or_conflicting_catalog_selection_is_unmatched(subject, key):
    assert match_subject(LearningVisual(subject=subject, assetKey=key)) is None


def test_visual_cannot_mix_catalog_and_uploaded_image_sources():
    with pytest.raises(ValidationError):
        LearningVisual(subject="cat", assetKey="cat", imageBlockId="uploaded-block")


@pytest.mark.parametrize("use_key", [False, True])
def test_bilingual_cat_on_second_page_compiles_to_the_existing_asset(classroom_fixture, use_key):
    outline, draft = classroom_fixture
    visual = LearningVisual(subject="小猫 cat", assetKey="cat" if use_key else None)
    draft.pages[1].activity.materials = [visual]
    draft.pages[1].activity.answer = ["It's a cat."]
    document = make_document((outline, draft))
    expected = next(item["asset"].id for item in builtin_library() if item["key"] == "cat")
    assert next(e.assetId for e in document.pages[1].elements if e.type == "image") == expected


def test_selected_asset_checks_answer_and_label_even_without_an_animal_name(classroom_fixture):
    outline, draft = classroom_fixture
    draft.pages[2].activity.materials = [
        LearningVisual(subject="a friendly pet with whiskers", assetKey="cat", label="cat")
    ]
    draft.pages[2].activity.content = ["It's a cat."]
    assert make_document((outline, draft))
    draft.pages[2].activity.content = ["It's a duck."]
    with pytest.raises(AppError) as error:
        make_document((outline, draft))
    assert error.value.code == "draft_invalid"
