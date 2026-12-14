import io
import json

import pytest
from docx import Document
from PIL import Image
from playwright.sync_api import sync_playwright
from pptx import Presentation
from pydantic import SecretStr
from sqlalchemy import func, select, update

from app.core.errors import AppError
from app.generation_schemas import CourseDraft, GenerationRequest, TeachingOutline
from app.repositories.models import Deck, GenerationJob
from app.services import generation
from app.services.exports import build_pptx, render_document


@pytest.fixture
def generation_environment(environment, monkeypatch):
    app, settings = environment
    settings.llm_api_key = SecretStr("unit-test-key")
    settings.llm_base_url = "https://model.example.test/v1"
    settings.llm_model = "test-model"
    outline = TeachingOutline.model_validate(
        {
            "title": "What's your name?",
            "topic": "What's your name?",
            "subject": "英语",
            "grade": "小学三年级",
            "objectives": [
                {"description": "Ask and answer names.", "assessment": "Introduce a partner."}
            ],
            "stages": [
                {
                    "name": "Meet a friend",
                    "durationMin": 20,
                    "activities": ["Model a greeting."],
                    "assessment": "Listen to each pair.",
                },
                {
                    "name": "Practice and review",
                    "durationMin": 20,
                    "activities": ["Change partners."],
                    "assessment": "Exit question.",
                },
            ],
            "pages": [
                {
                    "title": "What's your name?",
                    "kind": "cover",
                    "stageIndex": 0,
                    "summary": "Meet a new friend.",
                },
                {
                    "title": "Meet Amy",
                    "kind": "scene",
                    "stageIndex": 0,
                    "summary": "A first-day greeting.",
                },
                {
                    "title": "Your turn",
                    "kind": "dialogue",
                    "stageIndex": 1,
                    "summary": "Ask a partner.",
                },
                {
                    "title": "Today we learned",
                    "kind": "summary",
                    "stageIndex": 1,
                    "summary": "Review the exchange.",
                },
            ],
        }
    )
    draft = CourseDraft(
        pages=[
            {
                "paragraphs": ["A: What's your name?", "B: My name is Amy."],
                "notes": "Model the dialogue. Let pupils practise in pairs. Listen for a clear response.",
            }
            for _ in range(4)
        ]
    )

    def model(config, contract, system, user, **kwargs):
        return outline if issubclass(contract, TeachingOutline) else draft

    monkeypatch.setattr(generation, "generate_json", model)
    return app, settings, outline, draft


def test_generation_outline_confirmation_and_rendered_document(
    client, generation_environment, application_logs
):
    app, settings, _, _ = generation_environment
    request = {
        "idempotencyKey": "english-lesson",
        "prompt": "生成小学三年级英语课件，主题 What's your name?",
        "pageCount": 4,
    }
    response = client.post("/api/generations", json=request)
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    assert client.post("/api/generations", json=request).json()["id"] == job_id
    assert (
        client.post(
            "/api/generations", json={**request, "prompt": "another teaching request"}
        ).status_code
        == 409
    )
    assert generation.run_generation(job_id, settings, app.state.sessions)
    job = client.get(f"/api/generations/{job_id}").json()
    assert job["status"] == "awaiting_confirmation"
    assert (
        client.post(f"/api/generations/{job_id}/confirm", json={"planHash": "0" * 64}).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/generations/{job_id}/confirm", json={"planHash": job["planHash"]}
        ).status_code
        == 200
    )
    assert generation.run_generation(job_id, settings, app.state.sessions)
    completed = client.get(f"/api/generations/{job_id}").json()
    assert completed["status"] == "succeeded", completed
    assert not generation.run_generation(job_id, settings, app.state.sessions)
    document = client.get(f"/api/decks/{completed['deckId']}").json()
    assert document["spec"]["grade"] == "小学三年级"
    assert len(document["pages"]) == 4
    assert "My name is Amy" in str(document)
    assert document["evidence"] == []
    assert document["pages"][0]["layoutId"] == "english-cover"
    assert any(element["type"] == "image" for element in document["pages"][0]["elements"])
    assert document["spec"]["layoutSetRef"]["id"] == "english-studio"
    events = [record.getMessage().split()[0] for record in application_logs.records]
    expected = [
        "generation_queued",
        "outline_started",
        "outline_awaiting_confirmation",
        "outline_confirmed",
        "content_started",
        "document_built",
        "layout_check_started",
        "layout_check_passed",
        "courseware_save_started",
        "generation_succeeded",
    ]
    assert all(event in events for event in expected)
    assert [events.index(event) for event in expected] == sorted(
        events.index(event) for event in expected
    )
    assert all(
        record.job_id == job_id
        for record in application_logs.records
        if record.name.startswith("ppt_agent")
    )
    assert request["prompt"] not in application_logs.text


def test_cancelled_model_result_cannot_publish(client, generation_environment, monkeypatch):
    app, settings, outline, _ = generation_environment
    job_id = client.post(
        "/api/generations",
        json={"idempotencyKey": "cancel", "prompt": "生成三年级英语课件", "pageCount": 4},
    ).json()["id"]

    def cancelled_model(*args, **kwargs):
        assert client.post(f"/api/generations/{job_id}/cancel", json={}).status_code == 200
        return outline

    monkeypatch.setattr(generation, "generate_json", cancelled_model)
    assert not generation.run_generation(job_id, settings, app.state.sessions)
    assert client.get(f"/api/generations/{job_id}").json()["status"] == "cancelled"
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Deck)) == 0


def test_late_cancel_during_render_rolls_back_deck(client, generation_environment, monkeypatch):
    app, settings, _, draft = generation_environment
    job_id = client.post(
        "/api/generations",
        json={"idempotencyKey": "cancel-render", "prompt": "生成三年级英语课件", "pageCount": 4},
    ).json()["id"]
    generation.run_generation(job_id, settings, app.state.sessions)
    job = client.get(f"/api/generations/{job_id}").json()
    client.post(f"/api/generations/{job_id}/confirm", json={"planHash": job["planHash"]})

    calls = []

    def model(*args, **kwargs):
        calls.append(1)
        return draft

    def cancel_render(*args):
        client.post(f"/api/generations/{job_id}/cancel", json={})
        raise AppError(422, "layout_invalid", "测试排版问题")

    monkeypatch.setattr(generation, "generate_json", model)
    monkeypatch.setattr(generation, "render_document", cancel_render)
    assert not generation.run_generation(job_id, settings, app.state.sessions)
    assert len(calls) == 1
    with app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(Deck)) == 0


def test_generation_failure_retry_and_quota(client, generation_environment, monkeypatch):
    app, settings, _, _ = generation_environment
    job_id = client.post(
        "/api/generations",
        json={"idempotencyKey": "failure", "prompt": "生成三年级英语课件", "pageCount": 4},
    ).json()["id"]

    def fail(*args, **kwargs):
        raise AppError(504, "model_timeout", "模型响应超时")

    monkeypatch.setattr(generation, "generate_json", fail)
    assert not generation.run_generation(job_id, settings, app.state.sessions)
    assert client.get(f"/api/generations/{job_id}").json()["errorCode"] == "model_timeout"
    assert client.post(f"/api/generations/{job_id}/retry", json={}).json()["status"] == "queued"
    with app.state.sessions() as db:
        db.execute(
            update(GenerationJob)
            .where(GenerationJob.id == job_id)
            .values(status="failed", attempt=6)
        )
        db.commit()
    assert client.post(f"/api/generations/{job_id}/retry", json={}).status_code == 409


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


def test_model_config_and_material_scope(client, environment):
    app, settings = environment
    settings.llm_api_key = SecretStr("")
    assert client.get("/api/generation/config").json()["configured"] is False
    assert (
        client.post(
            "/api/generations",
            json={"idempotencyKey": "missing-model", "prompt": "生成小学三年级英语教学课件"},
        ).status_code
        == 503
    )


def test_text_pdf_and_scanned_pdf_boundaries(client):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chromium")
        page = browser.new_page()
        page.set_content("<h1>English lesson</h1><p>What is your name? My name is Amy.</p>")
        text_pdf = page.pdf()
        browser.close()
    response = client.post(
        "/api/materials", files={"file": ("lesson.pdf", text_pdf, "application/pdf")}
    )
    assert response.status_code == 201, response.text
    assert "My name is Amy" in str(response.json()["blocks"])
    scan = io.BytesIO()
    Image.new("RGB", (240, 240), "white").save(scan, "PDF")
    rejected = client.post(
        "/api/materials", files={"file": ("scan.pdf", scan.getvalue(), "application/pdf")}
    )
    assert rejected.status_code == 422, rejected.text
    assert "原生文字" in rejected.json()["message"]


def test_changed_model_endpoint_requires_new_job(client, generation_environment, monkeypatch):
    app, settings, _, _ = generation_environment
    response = client.post(
        "/api/generations",
        json={
            "idempotencyKey": "endpoint-change",
            "prompt": "生成小学三年级英语课件",
            "pageCount": 4,
        },
    )
    job_id = response.json()["id"]
    settings.llm_base_url = "https://different.example.test/v1"

    def unexpected_call(*args, **kwargs):
        pytest.fail("Changed endpoints must be rejected before any model request")

    monkeypatch.setattr(generation, "generate_json", unexpected_call)
    assert not generation.run_generation(job_id, settings, app.state.sessions)
    assert client.get(f"/api/generations/{job_id}").json()["errorCode"] == "model_config_changed"


def test_schema_valid_dense_pages_fit_without_losing_content(generation_environment):
    _, settings, outline, original_draft = generation_environment
    draft = original_draft.model_copy(deep=True)
    draft.pages[0].heading = "课堂交流练习" * 8
    draft.pages[0].paragraphs = ["课堂交流练习" * 10 for _ in range(5)]
    draft.pages[1].paragraphs = ["课堂对话练习"]
    draft.pages[1].columns = ["Name", "Question", "Answer"]
    draft.pages[1].rows = [["Amy", "Your name?", "Amy"] for _ in range(5)]
    request = GenerationRequest(
        idempotencyKey="dense-layout",
        prompt="生成小学三年级英语教学课件",
        pageCount=4,
        templateId="teaching-basic",
    )
    document = generation.build_document(
        GenerationJob(id="dense-layout", model="fixture"), request, outline, draft, []
    )
    with pytest.raises(AppError) as failed:
        render_document(document, {}, settings)
    assert failed.value.code == "layout_invalid"
    assert any(
        issue["measuredHeightPx"] > issue["allowedHeightPx"]
        for issue in failed.value.details["diagnostics"]
    )
    fitted, compacted = generation.fit_document(document, {}, settings)
    assert compacted
    assert fitted.pages[0].layoutVariant == fitted.pages[1].layoutVariant == "compact"
    assert fitted.pages[2].layoutVariant == "default"
    before, after = document.model_dump(), fitted.model_dump()
    for original, changed in zip(before["pages"], after["pages"], strict=True):
        changed["layoutVariant"] = original["layoutVariant"]
    assert before == after
    snapshot, rasters = render_document(fitted, {}, settings)
    data, _ = build_pptx(fitted, snapshot, rasters)
    deck = Presentation(io.BytesIO(data))
    table = next(shape.table for shape in deck.slides[1].shapes if shape.has_table)
    assert table.cell(0, 0).text_frame.paragraphs[0].runs[0].font.size.pt == 20
    assert table.cell(0, 0).margin_left == 8 * 9525


def test_layout_failure_retains_diagnostics_and_generated_content(client, generation_environment):
    app, settings, _, draft = generation_environment
    draft.pages[0].paragraphs = ["课堂交流练习" * 23 for _ in range(5)]
    request = {
        "idempotencyKey": "too-dense",
        "prompt": "生成小学三年级英语教学课件",
        "pageCount": 4,
    }
    job_id = client.post("/api/generations", json=request).json()["id"]
    generation.run_generation(job_id, settings, app.state.sessions)
    plan = client.get(f"/api/generations/{job_id}").json()
    client.post(f"/api/generations/{job_id}/confirm", json={"planHash": plan["planHash"]})
    assert not generation.run_generation(job_id, settings, app.state.sessions)
    result = client.get(f"/api/generations/{job_id}").json()
    assert result["errorCode"] == "layout_invalid"
    assert result["report"]["details"]["diagnostics"][0]["pageId"] == "p1"
    content = json.loads((settings.data_root / result["report"]["draftKey"]).read_text("utf-8"))
    assert content["pages"][0]["paragraphs"] == draft.pages[0].paragraphs
