import io
import zipfile
from copy import deepcopy
from types import SimpleNamespace

import pytest
from lxml import etree as ET

from app.core.errors import AppError
from app.core.identifiers import fingerprint
from app.schemas.generation import ClassroomDraftPage, InitialDisplayPlan, LearningActivity, LearningVisual, PageTeachingPlan
from app.schemas.native_template import NativeBindings
from app.schemas.template_recognition import RecognizedObject, RecognizedPage
from app.services.generation.regions import allocate, native_regions
from app.services.generation.sequence import ordered_native_sequence
from app.services.generation.filling import fill_native
from app.services.pptx.package import Package, first
from app.services.pptx.scan import scan
from app.services.templates.bindings import compile_bindings, compile_page
from app.services.templates.naming import validate_named_slide, validate_named_template
from app.services.templates.recognition import recognition_context
from app.services.templates.validation import validate_bindings


def object_fact(object_id, name, *, kind="text", paragraphs=None, animations=None):
    paragraphs = (paragraphs if paragraphs is not None else ["Hello, friends!"]) if kind == "text" else []
    style = {
        "fontSizePt": 24, "lineHeightPt": 30, "paragraphAfterPt": 0,
        "marginsEmu": {side: 0 for side in ("lIns", "rIns", "tIns", "bIns")},
        "paragraphMarginsEmu": {side: 0 for side in ("marL", "marR", "indent")},
    }
    return {
        "id": str(object_id), "name": name, "sha256": "a" * 64, "kind": kind,
        "nativeType": "pic" if kind == "image" else "sp", "hidden": False,
        "groupIds": [], "grouped": False, "dynamicSupported": True, "limitations": [],
        "imageRegionSupported": False, "freezeAutoFit": False,
        "text": "\n".join(paragraphs), "paragraphs": paragraphs,
        "runCounts": [1] * len(paragraphs), "uniformRuns": [True] * len(paragraphs),
        "styles": [deepcopy(style) for _ in paragraphs], "description": "示例说明",
        "frame": {"x": 0, "y": 0, "w": 5486400, "h": 2743200, "rotation": 0},
        "animations": animations or [],
        "exampleImages": [{"part": "ppt/media/example.png", "relationshipId": "rIdImage", "sha256": "b" * 64}] if kind == "image" else [],
    }


def slide_fact(objects, number=1):
    return {"slideId": str(255 + number), "pageNumber": number, "objects": objects, "notes": "", "limitations": [], "transition": {"attributes": {}, "effects": ["fade"]}}


def recognized(objects, fields=None):
    return RecognizedPage(name="通用页面", reason="按对象示例识别内容来源", objects=[
        RecognizedObject(objectIndex=index, usage="fixed" if obj["name"].startswith("固定_") else "dynamic", sources=[] if obj["name"].startswith("固定_") else (fields[index] if fields else ["image"] if obj["kind"] == "image" else ["content"]), readingOrder=index)
        for index, obj in enumerate(objects)
    ])


def scan_fact(slides):
    return {"sourceSha256": "c" * 64, "widthEmu": 12192000, "heightEmu": 6858000, "slides": slides}


def planning_media_fact(object_id, kind):
    obj = object_fact(object_id, f"替换{'音频' if kind == 'audio' else '视频'}_教学素材", kind=kind)
    obj.update(nativeType="pic", dynamicSupported=False, mediaReplacementSupported=True, media=True)
    obj["mediaInfo"] = {
        "objectId": str(object_id), "kind": kind, "frame": deepcopy(obj["frame"]),
        "resources": [{"relationshipId": "rIdMedia", "relationshipType": f"http://schemas.openxmlformats.org/officeDocument/2006/relationships/{kind}", "part": f"ppt/media/{kind}.mp4", "sha256": "b" * 64, "contentType": f"{kind}/mp4", "sizeBytes": 10, "references": [{"element": f"{{http://schemas.openxmlformats.org/drawingml/2006/main}}{kind}File", "attribute": "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}link"}]}],
    }
    return obj


def test_media_capabilities_preserve_page_order_and_plan_missing_images():
    from app.services.generation.media import validate_media_intents
    from app.schemas.generation import MediaIntent

    slides, recognitions = [], []
    for number, kind in enumerate(["text", "image", "audio", "video", "text", "text"], 1):
        objs = [planning_media_fact(1, kind)] if kind in {"audio", "video"} else [object_fact(1, "替换图片_主体" if kind == "image" else "替换文字_正文", kind=kind)]
        slides.append(slide_fact(objs, number))
        recognitions.append(recognized(objs, fields=[[kind if kind != "text" else "content"]]).model_dump())
    scanned = scan_fact(slides)
    bindings = compile_bindings("mixed", "多媒体教学", scanned, recognitions)
    sequence, omitted = ordered_native_sequence(bindings, scanned, 5, False, media_planning=True)
    assert [page.sourcePageNumber for page in sequence] == [1, 2, 3, 4, 6]
    assert not omitted
    body = bindings.prototypes[2]
    intent = MediaIntent(kind="audio", slotId="slot_1", objectId="1", sourceIndex=0, purpose="感受活动节奏")
    validate_media_intents([intent], body, 2)
    with pytest.raises(AppError) as missing:
        validate_media_intents([], body, 2)
    assert missing.value.details["slotId"] == "slot_1"
    with pytest.raises(AppError):
        validate_media_intents([intent.model_copy(update={"objectId": "99"})], body, 2)


def test_media_duration_uses_explicit_native_window_and_preserves_unknown_duration():
    from app.schemas.generation import PageTeachingPlan
    from app.services.generation.media import duration_window, validate_media_plan

    obj = planning_media_fact(1, "video")
    obj["mediaInfo"]["playback"] = [{"kind": "video", "timing": {"dur": "6000"}}]
    prototype = compile_page(slide_fact([obj]), recognized([obj], fields=[["video"]]), role="body")
    teaching = PageTeachingPlan(mainTask="观察花园场景", taskType="observe", firstDisplay={"prompt": ""}, answerReveal=False, media=[{"kind": "video", "slotId": "slot_1", "objectId": "1", "sourceIndex": 0, "purpose": "观察场景", "content": "小猫在花园里行走", "style": "儿童绘本风格", "targetDurationSeconds": 8}])
    assert duration_window(prototype.slots[0])["max"] == 6
    with pytest.raises(AppError) as duration:
        validate_media_plan(teaching, prototype, 0)
    assert duration.value.code == "native_media_duration" and duration.value.details["slotId"] == "slot_1"
    prototype.slots[0].media.playback[0]["timing"]["dur"] = "indefinite"
    assert duration_window(prototype.slots[0])["nativeMaxSeconds"] is None
    validate_media_plan(teaching, prototype, 0)


@pytest.mark.parametrize("mode,lyrics", [("music", ""), ("song", "Hello! Hi!"), ("song", ""), ("song", "   "), ("song", "[Instrumental]"), ("speech", ""), ("dialogue", ""), ("speech", "[Instrumental]"), ("tts", "Hello! Hi!")])
def test_current_page_and_region_contracts_reject_missing_vocal_text_or_unknown_mode(mode, lyrics):
    from pydantic import ValidationError
    from app.schemas.native_planning import NativePageTeachingDraft, NativeRegionRepair

    media = {"kind": "audio", "slotId": "slot_1", "objectId": "1", "sourceIndex": 0, "purpose": "学习问候语", "content": "演唱问候语", "style": "清晰童声演唱", "audioMode": mode, "lyrics": lyrics, "targetDurationSeconds": 20}
    with pytest.raises(ValidationError):
        NativePageTeachingDraft(pageId="p1", title="Hello", teaching={"mainTask": "学习问候语", "taskType": "demonstrate", "firstDisplay": {"prompt": ""}, "answerReveal": False, "media": [media]})
    with pytest.raises(ValidationError):
        NativeRegionRepair(pageId="p1", regionId="slot_1", changes=[{"field": "audio", "media": [media]}])


def test_historical_instrumental_plan_remains_readable_but_is_rejected_in_new_planning():
    from app.schemas.native_planning import NativePageTeaching
    from app.services.generation.media import validate_generated_audio

    legacy = NativePageTeaching(pageId="p1", title="Hello", teaching={"mainTask": "参与活动", "taskType": "practice", "firstDisplay": {"prompt": ""}, "answerReveal": False, "media": [{"kind": "audio", "slotId": "slot_1", "objectId": "1", "sourceIndex": 0, "purpose": "活动节奏", "content": "纯音乐伴奏", "style": "木琴，无人声", "audioMode": "music", "targetDurationSeconds": 20}]})
    evidence = legacy.model_dump(mode="json")
    with pytest.raises(AppError) as invalid:
        validate_generated_audio(legacy.teaching, 0)
    assert invalid.value.code == "native_media_plan"
    assert legacy.model_dump(mode="json") == evidence
    assert NativePageTeaching.model_validate(evidence) == legacy


@pytest.mark.parametrize("mode,text", [("speech", "This is my family."), ("dialogue", "[Girl] Who is she?\n[Boy] My sister.")])
def test_specialized_audio_contract_and_region_repair_allow_spoken_modes(mode, text):
    from app.schemas.native_planning import NativePageTeachingDraft, NativeRegionRepair
    from app.services.generation.page_constraints import _media_model

    intent = {"kind": "audio", "slotId": "slot_1", "objectId": "1", "sourceIndex": 0, "purpose": "学习家庭成员表达"}
    contract = _media_model("TeachingAudio", intent, {"targetDurationSeconds": {"min": 1, "max": 30}})
    data = {"slotId": "slot_1", "audioMode": mode, "lyrics": text, "content": "本页教学音频", "style": "适合三年级，清晰英语", "targetDurationSeconds": 20}
    media = contract.model_validate(data).model_dump(mode="json")
    assert media["audioMode"] == mode and media["lyrics"] == text
    assert "audioMode" in contract.model_json_schema()["properties"]
    assert contract.model_json_schema()["properties"]["audioMode"]["enum"] == ["speech", "dialogue"]
    draft = NativePageTeachingDraft(pageId="p1", title="Family", teaching={"mainTask": "学习家庭成员表达", "taskType": "demonstrate", "firstDisplay": {"prompt": ""}, "answerReveal": False, "media": [media]})
    patch = NativeRegionRepair(pageId="p1", regionId="slot_1", changes=[{"field": "audio", "media": [media]}])
    assert draft.teaching.media[0].lyrics == patch.changes[0].media[0].lyrics == text


def test_media_outline_keeps_parallel_drafts_repairs_only_one_object_and_confirms_without_assets(environment, monkeypatch):
    from threading import Barrier, get_ident
    from fastapi.testclient import TestClient
    from app.repositories.models import GenerationJob
    from app.schemas.generation import GenerationRequest
    from app.schemas.native_planning import NativeLessonPlan, NativePageTeachingDraft, NativeRegionRepair
    from app.services.generation import assembly, page_drafts, planning
    from app.services.model.diagnostics import ModelDiagnostics
    from app.services.pptx.layout import LAYOUT_POLICY

    app, settings = environment
    settings.outline_page_concurrency = 4
    coordinator = get_ident()
    render_barrier, rendered_pages = Barrier(4), []
    objects_by_page = [[object_fact(1, "替换文字_主题")], [object_fact(1, "替换图片_小猫", kind="image")], [planning_media_fact(1, "audio"), planning_media_fact(2, "video")], [object_fact(1, "固定_结束背景", kind="image")]]
    slides = [slide_fact(objs, index + 1) for index, objs in enumerate(objects_by_page)]
    recognitions = [recognized(objs, fields=[["audio"], ["video"]] if index == 2 else None).model_dump() for index, objs in enumerate(objects_by_page)]
    scanned = scan_fact(slides)
    bindings = compile_bindings("mixed", "多媒体课堂", scanned, recognitions)
    pair = fingerprint({"sourceSha256": bindings.sourceSha256, "bindingsSha256": fingerprint(bindings.model_dump(mode="json"))})
    request = GenerationRequest(prompt="Plan a garden lesson", templateId="mixed", pageCount=4, idempotencyKey="media-outline")
    job = SimpleNamespace(id="media-outline", native_planning=None, template_input={"packageFingerprint": pair}, request=request.model_dump(mode="json"), model="fixture", endpoint="unused", attempt=1)
    pages = []
    for index, prototype in enumerate(bindings.prototypes):
        uses = [{"kind": slot.kind, "slotId": slot.id, "objectId": slot.target.objectId, "sourceIndex": slot.sources[0].start, "purpose": "观察花园场景" if slot.kind != "audio" else "通过自然朗读学习问候语"} for slot in prototype.slots if slot.kind != "text"]
        pages.append({"pageId": f"p{index + 1}", "title": ["Garden", "Look", "Observe", "Goodbye"][index], "kind": "cover" if index == 0 else "summary" if index == 3 else "scene", "stageIndex": 0 if index < 2 else 1, "summary": "完成本页学习任务", "studentAction": "参与课堂活动", "activityType": "cover" if index == 0 else "summary" if index == 3 else "observe", "mainTask": "认识花园里的事物", "knowledgePoints": ["garden"], "mediaUses": uses})
    lesson = NativeLessonPlan(title="Garden", topic="Garden", subject="英语", grade="三年级", objectives=[{"description": "认识花园场景", "assessment": "描述所见事物"}], stages=[{"name": "观察", "activities": ["认识场景"], "assessment": "指出事物"}, {"name": "表达", "activities": ["参与活动"], "assessment": "交流所见"}], mediaStyle="柔和儿童绘本视觉，轻快的课堂音乐", pages=pages)

    def requirement(intent):
        result = {**intent, "content": "小猫在花园中活动", "style": "柔和儿童绘本插画"}
        if intent["kind"] == "audio":
            result.update(content="自然朗读课堂问候语", style="清晰亲切的人声，自然语速，无伴奏", audioMode="speech", lyrics="Hello! Hi!", targetDurationSeconds=20)
        elif intent["kind"] == "video":
            result.update(content="[Shot 1] 小猫在花园里缓慢行走，平稳跟随镜头", targetDurationSeconds=8, soundscape="轻微鸟鸣")
        return result

    def draft(settings, contract, prompt, context, **kwargs):
        assert contract is NativePageTeachingDraft
        assert context["materialSources"]["audioCapabilities"] == ["speech", "dialogue"]
        assert context["materialSources"]["instrumentalAvailable"] is False
        brief = context["pagePlans"][0]["brief"]
        index = int(brief["pageId"][1:]) - 1
        media = [requirement(item) for item in brief["mediaUses"]]
        if index == 2:
            media[1]["objectId"] = "999"  # Schema-valid, semantically wrong binding.
        return NativePageTeachingDraft(pageId=brief["pageId"], title=brief["title"], teaching={"mainTask": brief["mainTask"], "taskType": "introduce" if index == 0 else "summarize" if index == 3 else "observe", "firstDisplay": {"prompt": "", "content": ["Hello."] if index == 0 else []}, "answerReveal": False, "materials": [{"subject": "cat", "query": "cat in garden"}] if index == 1 else [], "media": media})

    repairs, checkpoints = [], []

    def select_or_repair(settings, contract, prompt, context, **kwargs):
        assert context["materialSources"]["audioCapabilities"] == ["speech", "dialogue"]
        if contract is NativeLessonPlan:
            return lesson
        assert contract is NativeRegionRepair
        repairs.append(deepcopy(context))
        return NativeRegionRepair(pageId="p3", regionId="slot_2", changes=[{"field": "video", "media": [requirement(pages[2]["mediaUses"][1])]}])

    def render(*args, **kwargs):
        blueprint = args[3]
        # All four page pipelines must reach native rendering concurrently.
        render_barrier.wait(timeout=5)
        rendered_pages.append(blueprint.pageId)
        return {"status": "validated", "layoutPolicy": LAYOUT_POLICY, **({"scope": "text-and-template-geometry", "mediaValidated": False} if blueprint.pendingMedia else {})}

    def checkpoint(value, stage):
        assert get_ident() == coordinator
        checkpoints.append((stage, deepcopy(value)))

    monkeypatch.setattr(page_drafts, "generate_json", draft)
    monkeypatch.setattr(planning, "generate_json", select_or_repair)
    monkeypatch.setattr(planning, "render_native_page", render)
    outline, state = planning.plan_native_outline(job, request, {"request": request.model_dump(mode="json")}, [], None, b"structural input only", bindings, scanned, settings, app.state.sessions, deadline=None, diagnostics=ModelDiagnostics(settings, "data/diagnostics/media-outline"), ensure_active=lambda: None, checkpoint=checkpoint)
    assert state["schemaVersion"] == "native-outline/4"
    assert len(state["drafts"]) == len(state["pages"]) == 4
    assert len(state["pendingMedia"]) == 3
    assert state["repairCounts"] == {"p3": 1}
    assert set(rendered_pages) == {"p1", "p2", "p3", "p4"}
    assert [page.title for page in outline.pages] == ["Garden", "Look", "Observe", "Goodbye"]
    assert len(repairs) == 1 and repairs[0]["repair"]["regionId"] == "slot_2"
    assert outline.pages[2].teaching.media[0].model_dump() == requirement(pages[2]["mediaUses"][0]) | {"composition": "", "soundscape": "", "music": ""}
    assert outline.pages[2].teaching.media[1].objectId == "2"
    assert any(stage == "teaching-planning" and len(value["drafts"]) > 0 for stage, value in checkpoints)
    job.plan, job.native_planning = outline.model_dump(mode="json"), state

    def unexpected_work(*args, **kwargs):
        pytest.fail("A resumed validated page must not call the model or renderer")

    monkeypatch.setattr(page_drafts, "generate_json", unexpected_work)
    monkeypatch.setattr(planning, "generate_json", unexpected_work)
    monkeypatch.setattr(planning, "render_native_page", unexpected_work)
    resumed, resumed_state = planning.plan_native_outline(job, request, {"request": request.model_dump(mode="json")}, [], None, b"structural input only", bindings, scanned, settings, app.state.sessions, deadline=None, diagnostics=ModelDiagnostics(settings, "data/diagnostics/media-outline-resume"), ensure_active=lambda: None, checkpoint=checkpoint)
    assert resumed == outline
    assert resumed_state["validatedInput"] == state["validatedInput"]
    assert resumed_state["repairCounts"] == {"p3": 1}

    # A changed validation hash invalidates only that page's cached render.
    rerendered = []
    reports = {page_id: deepcopy(value["render"]) for page_id, value in resumed_state["layoutValidation"].items()}
    resumed_state["layoutValidation"]["p2"]["blueprintHash"] = "0" * 64
    job.native_planning = resumed_state

    def rerender(*args, **kwargs):
        page_id = args[3].pageId
        rerendered.append(page_id)
        return reports[page_id]

    monkeypatch.setattr(planning, "render_native_page", rerender)
    resumed, job.native_planning = planning.plan_native_outline(job, request, {"request": request.model_dump(mode="json")}, [], None, b"structural input only", bindings, scanned, settings, app.state.sessions, deadline=None, diagnostics=ModelDiagnostics(settings, "data/diagnostics/media-outline-rerender"), ensure_active=lambda: None, checkpoint=checkpoint)
    assert resumed == outline
    assert rerendered == ["p2"]
    with app.state.sessions() as db:
        _, preflight = planning.load_native_preflight(job, bindings, scanned, settings, db, require_assets=False)
        with pytest.raises(AppError) as pending:
            planning.load_native_preflight(job, bindings, scanned, settings, db)
        assert pending.value.code == "native_materials_pending"

    # The unpublished layout derivative retains native media, and checks labels
    # without treating the template examples as generated assets.
    original = preflight.pages[1].model_dump(mode="json")
    captured = {}

    def fill_preview(pptx, bindings, scanned, draft, blueprints, db, settings, **kwargs):
        captured.update(blueprint=blueprints[0], labels=kwargs["preview_image_labels"])
        return b"unpublished layout derivative", {}, [], []

    monkeypatch.setattr(assembly, "fill_native", fill_preview)
    monkeypatch.setattr(assembly, "render_native", lambda *args, **kwargs: {"status": "validated", "layoutPolicy": LAYOUT_POLICY})
    rendered = assembly.render_native_page(b"source", bindings, scanned, preflight.pages[1], None, settings, deadline=None)
    assert rendered["mediaValidated"] is False
    assert captured["blueprint"].prototype.slots == [] and captured["labels"] == [[""]]
    assert preflight.pages[1].model_dump(mode="json") == original

    with app.state.sessions() as db:
        db.add(GenerationJob(id=job.id, idempotency_key=job.id, request_hash=fingerprint(job.request), request=job.request, template_input=job.template_input, native_planning=state, model="fixture", endpoint="unused", status="awaiting_confirmation", stage="outline", plan=job.plan, report={"outlineTemplateValidated": True}))
        db.commit()
    monkeypatch.setattr("app.generation_api.load_snapshot", lambda *args: (b"source", bindings, scanned))
    monkeypatch.setattr("app.services.generation.workflow.load_snapshot", lambda *args: (b"source", bindings, scanned))
    with TestClient(app) as client:
        confirmation = {"planHash": fingerprint(job.plan)}
        assert client.post(f"/api/generations/{job.id}/cancel").json()["status"] == "cancelled"
        resumed = client.post(f"/api/generations/{job.id}/resume", json={**confirmation, "idempotencyKey": "resume-unconfirmed"})
        assert resumed.status_code == 202 and resumed.json()["status"] == "awaiting_confirmation"
        continued_id = resumed.json()["id"]
        assert continued_id != job.id and resumed.json()["planHash"] == confirmation["planHash"]
        assert client.get(f"/api/generations/{continued_id}/materials").json() == []
        settings.asset_mcp_url = "http://assets.invalid/mcp"
        result = client.post(f"/api/generations/{continued_id}/confirm", json=confirmation)
        assert result.status_code == 200 and result.json()["status"] == "awaiting_assets"
        assert len(result.json()["report"]["pendingMedia"]) == 3
        tasks = client.get(f"/api/generations/{continued_id}/materials").json()
        assert len(tasks) == 3
        assert client.post(f"/api/generations/{continued_id}/confirm", json=confirmation).json()["status"] == "awaiting_assets"
        assert client.post(f"/api/generations/{continued_id}/cancel").json()["status"] == "cancelled"
        from PIL import Image
        from app.core.identifiers import digest
        from app.core.storage import LocalStorage
        from app.repositories.models import Asset, AssetGenerationTask
        picture = io.BytesIO()
        Image.new("RGB", (8, 8), "green").save(picture, "PNG")
        image_bytes = picture.getvalue()
        image_sha = digest(image_bytes)
        image_key = f"data/generated-assets/{image_sha}/source.png"
        LocalStorage(settings.data_root).publish(image_key, image_bytes)
        with app.state.sessions() as db:
            assert tasks[0]["kind"] == "image"
            db.add(Asset(id="resumed-picture", sha256=image_sha, storage_key=image_key, media_type="image/png"))
            db.flush()
            ready_task = db.get(AssetGenerationTask, tasks[0]["id"])
            ready_task.status, ready_task.asset_id = "succeeded", "resumed-picture"
            ready_task.result = {"sha256": image_sha, "width": 8, "height": 8, "mediaType": "image/png", "sizeBytes": len(image_bytes)}
            existing_task = db.get(AssetGenerationTask, tasks[1]["id"])
            existing_task.remote_job_id, existing_task.status = "already-submitted", "processing"
            uncertain_task = db.get(AssetGenerationTask, tasks[2]["id"])
            uncertain_task.status, uncertain_task.attempt = "submission_unknown", 1
            db.commit()
        assert client.post(f"/api/generations/{continued_id}/resume", json={"planHash": "f" * 64, "idempotencyKey": "stale-resume"}).status_code == 409
        next_payload = {**confirmation, "idempotencyKey": "resume-confirmed"}
        continued = client.post(f"/api/generations/{continued_id}/resume", json=next_payload)
        assert continued.status_code == 202 and continued.json()["status"] == "awaiting_assets"
        next_id = continued.json()["id"]
        assert next_id != continued_id and continued.json()["plan"] == resumed.json()["plan"]
        resumed_tasks = client.get(f"/api/generations/{next_id}/materials").json()
        assert {task["id"] for task in resumed_tasks} == {task["id"] for task in tasks}
        ready_view = next(task for task in resumed_tasks if task["id"] == tasks[0]["id"])
        assert ready_view["status"] == "succeeded" and ready_view["assetId"] == "resumed-picture"
        assert client.get(ready_view["fileUrl"]).content == image_bytes
        assert next(task for task in resumed_tasks if task["id"] == tasks[1]["id"])["remoteJobId"] == "already-submitted"
        assert next(task for task in resumed_tasks if task["id"] == tasks[2]["id"])["status"] == "submission_unknown"
        assert client.post(f"/api/generations/{continued_id}/resume", json=next_payload).json()["id"] == next_id
        assert client.post(f"/api/generations/{continued_id}/resume", json={**confirmation, "idempotencyKey": "another-resume-click"}).json()["id"] == next_id
        assert client.get(f"/api/generations/{continued_id}").json()["status"] == "cancelled"
        assert client.get(f"/api/generations/{job.id}").json()["status"] == "cancelled"
    with app.state.sessions() as db:
        saved = db.get(GenerationJob, job.id)
        assert saved.plan == job.plan and saved.deck_id is None
        assert saved.native_planning["validatedInput"] == state["validatedInput"]


def test_image_media_style_repair_keeps_visuals_and_other_objects():
    from app.schemas.native_planning import NativePageTeaching, NativeRegionRepair
    from app.services.generation.planning import _apply_region_repair

    objs = [object_fact(1, "替换图片_主体一", kind="image"), object_fact(2, "替换图片_主体二", kind="image")]
    prototype = compile_page(slide_fact(objs), recognized(objs), role="body")
    media = [{"kind": "image", "slotId": f"slot_{index + 1}", "objectId": str(index + 1), "sourceIndex": index, "purpose": "观察对应主体", "content": subject, "style": "儿童绘本插画"} for index, subject in enumerate(["cat", "dog"])]
    previous = NativePageTeaching(pageId="p1", title="Look", teaching={"mainTask": "比较两个主体", "taskType": "observe", "firstDisplay": {"prompt": ""}, "answerReveal": False, "materials": [{"subject": "cat"}, {"subject": "dog"}], "media": media})
    repair = NativeRegionRepair(pageId="p1", regionId="slot_1", changes=[{"field": "image", "media": [{**media[0], "style": "柔和水彩，纯色背景"}]}])
    changed = _apply_region_repair(previous, repair, prototype, "slot_1")
    assert changed.teaching.materials == previous.teaching.materials
    assert next(item for item in changed.teaching.media if item.slotId == "slot_1").style == "柔和水彩，纯色背景"
    assert next(item for item in changed.teaching.media if item.slotId == "slot_2") == previous.teaching.media[1]
    repair.changes[0].media = [previous.teaching.media[1]]
    with pytest.raises(AppError) as scope:
        _apply_region_repair(previous, repair, prototype, "slot_1")
    assert scope.value.code == "outline_repair_scope"


def test_partial_local_image_matches_keep_indices_and_missing_images_become_requirements(environment, monkeypatch):
    from app.services.generation import planning
    from app.services.generation.media import pending_requirements, require_materials_ready
    from app.schemas.generation import PageTeachingPlan

    app, settings = environment
    media = [{"kind": "image", "slotId": f"slot_{index + 1}", "objectId": str(index + 1), "sourceIndex": index, "purpose": "观察对应主体", "content": subject, "style": "儿童绘本插画"} for index, subject in enumerate(["cat", "dog"])]
    teaching = PageTeachingPlan(mainTask="观察主体", taskType="observe", firstDisplay={"prompt": ""}, answerReveal=False, materials=[{"subject": "cat"}, {"subject": "dog"}], media=media)
    reference = {"id": "local-cat", "sha256": "a" * 64, "mediaType": "image/png", "source": "教材单元", "license": "教学使用", "allowedUses": ["display", "export"]}
    calls = []

    def retrieve(db, groups, snapshot, settings):
        calls.append(snapshot)
        groups[0][0].assetKey = "local-cat"
        return {"local-cat": reference}, {}, [{"score": .9, "assetId": "local-cat"}, {"score": .1, "assetId": None}]

    monkeypatch.setattr(planning, "retrieve_planned_visuals", retrieve)
    monkeypatch.setattr(planning, "_read_asset", lambda *args: (200, 100))
    empty, pending = planning._prepare_visuals(SimpleNamespace(teaching=teaching), 0, [], {"images": [], "profile": None}, settings, app.state.sessions, allow_pending=True)
    assert not calls and not empty
    assert [item["status"] for item in pending] == ["pending-generation", "pending-generation"]
    assert [item.sourceIndex for item in pending_requirements(teaching, empty, 0)] == [0, 1]
    prepared, report = planning._prepare_visuals(SimpleNamespace(teaching=teaching), 0, [], {"images": [{"assetId": "local-cat"}]}, settings, app.state.sessions, allow_pending=True)
    assert len(calls) == 1 and len(prepared) == 1 and prepared[0].sourceIndex == 0
    assert [item["status"] for item in report] == ["available", "pending-generation"]
    assert [item.sourceIndex for item in pending_requirements(teaching, prepared, 0)] == [1]
    ready_teaching = teaching.model_copy(deep=True, update={"materials": teaching.materials[:1], "media": teaching.media[:1]})
    assert pending_requirements(ready_teaching, prepared, 0) == []
    require_materials_ready(SimpleNamespace(pages=[SimpleNamespace(pendingMedia=[])]))

    def unavailable(*args):
        raise AppError(503, "textbook_model_unavailable", "检索环境不可用")

    monkeypatch.setattr(planning, "retrieve_planned_visuals", unavailable)
    with pytest.raises(AppError) as integrity:
        planning._prepare_visuals(SimpleNamespace(teaching=teaching), 0, [], {"images": [{"assetId": "local-cat"}]}, settings, app.state.sessions, allow_pending=True)
    assert integrity.value.code == "textbook_model_unavailable"


def test_names_are_authority_and_ambiguous_names_fail_with_location():
    obj = object_fact(1, "固定_品牌")
    choice = RecognizedPage(name="页面", reason="对象用途", objects=[RecognizedObject(objectIndex=0, usage="dynamic", sources=["content"])])
    with pytest.raises(AppError) as conflict:
        compile_page(slide_fact([obj]), choice, role="ending")
    assert conflict.value.code == "template_named_boundary"
    obj["name"] = "TextBox 1"
    with pytest.raises(AppError) as unmarked:
        validate_named_slide(slide_fact([obj], 3))
    assert unmarked.value.code == "template_object_name"
    assert unmarked.value.details["pageNumber"] == 3
    assert unmarked.value.details["objectId"] == "1"


def test_duplicate_names_wrong_types_and_hidden_replacements_are_rejected():
    first = object_fact(1, "替换文字_正文")
    second = object_fact(2, "替换文字_正文")
    with pytest.raises(AppError, match="唯一"):
        validate_named_slide(slide_fact([first, second]))
    second["name"] = "替换图片_主图"
    with pytest.raises(AppError) as mismatch:
        validate_named_slide(slide_fact([second]))
    assert mismatch.value.code == "template_named_operation"
    first["hidden"] = True
    with pytest.raises(AppError):
        validate_named_slide(slide_fact([first]))


def test_fixed_group_children_inherit_fixed_boundary():
    group = object_fact(1, "固定_插画组合", kind="fixed")
    child = object_fact(2, "Picture 1", kind="image")
    child.update(groupIds=["1"], grouped=True, dynamicSupported=False)
    declarations = validate_named_slide(slide_fact([group, child]))
    assert declarations["2"] == {"kind": "fixed", "hint": "插画组合", "inherited": True}
    child["name"] = "替换图片_主图"
    with pytest.raises(AppError) as conflict:
        validate_named_slide(slide_fact([group, child]))
    assert conflict.value.code == "template_fixed_group"


def test_bindings_keep_examples_background_transition_and_capacity_without_task_box():
    objects = [object_fact(1, "替换文字_正文", paragraphs=["Hello!", "My name is Amy."]), object_fact(2, "固定_页背景", kind="image")]
    slide = slide_fact(objects)
    page = compile_page(slide, recognized(objects), role="body")
    binding = NativeBindings(templateId="named", name="命名模板", sourceSha256="c" * 64, prototypes=[page])
    report = validate_bindings(binding, scan_fact([slide]))
    assert report["valid"], report
    assert binding.schemaVersion == "3.0.0"
    assert [source.field for slot in page.slots for source in slot.sources] == ["content"]
    assert page.slots[0].example.paragraphs == ["Hello!", "My name is Amy."]
    assert page.slots[0].semanticHint == "正文"
    assert page.slots[0].textCapacity["lines"] > 0
    assert page.objects[0].example.images[0].part == "ppt/media/example.png"
    assert page.objects[0].action == "keep"
    assert page.transition["effects"] == ["fade"]
    regions = native_regions(page, scan_fact([slide]))
    assert regions[page.slots[0].id]["example"]["text"] == "Hello!\nMy name is Amy."
    values = {"heading": ["仅供大纲的标题"], "task": [], "content": ["Hello!", "My name is Ann."], "support": [], "answer": [], "image": [], "imageLabel": []}
    assert allocate(page, slide, values, 0)[page.slots[0].id] == values["content"]
    values["task"] = ["未被绑定的任务不能丢弃"]
    with pytest.raises(AppError) as uncovered:
        allocate(page, slide, values, 0)
    assert uncovered.value.code == "native_binding_failed"


def test_multiple_regions_reserve_sample_paragraph_ranges():
    objects = [object_fact(1, "替换文字_左栏", paragraphs=["First", "Second"]), object_fact(2, "替换文字_右栏", paragraphs=["Third", "Fourth"])]
    page = compile_page(slide_fact(objects), recognized(objects), role="body")
    assert (page.slots[0].sources[0].start, page.slots[0].sources[0].stop) == (0, 2)
    assert (page.slots[1].sources[0].start, page.slots[1].sources[0].stop) == (2, None)


def test_fixed_ending_is_valid_but_middle_page_needs_replaceable_regions():
    fixed = [object_fact(1, "固定_结束背景", kind="image")]
    ending = compile_page(slide_fact(fixed), recognized(fixed), role="ending")
    assert not ending.slots and len(ending.objects) == 1
    assert ending.activities == ["summary"]
    with pytest.raises(AppError) as invalid:
        compile_page(slide_fact(fixed, 2), recognized(fixed), role="body")
    assert invalid.value.code == "template_empty_body"
    assert invalid.value.details["pageNumber"] == 2


def test_fixed_picture_prompt_is_never_promoted_to_image_slot():
    obj = object_fact(1, "固定_提示", paragraphs=["请插入图片"])
    obj["imagePrompt"] = True
    page = compile_page(slide_fact([obj]), recognized([obj]), role="ending")
    assert not page.slots and page.objects[0].action == "keep"


def test_later_caption_entrance_is_not_automatically_an_answer():
    def entrance(step):
        return {"scope": "object", "presetClass": "entr", "click": True, "clickStep": step, "interactive": False}
    objects = [object_fact(1, "替换图片_图片1", kind="image", animations=[entrance(1)]), object_fact(2, "替换文字_图片说明1", paragraphs=["ear"], animations=[entrance(2)])]
    choices = recognized(objects, fields=[["image"], ["imageLabel"]])
    choices.objects[0].labelObjectIndex = 1
    direct = compile_page(slide_fact(objects), choices, role="body")
    assert direct.slots[1].presentation == "native-entrance"
    choices.objects[1].revealLabel = True
    revealed = compile_page(slide_fact(objects), choices, role="body")
    assert revealed.slots[1].presentation == "answer-reveal"


@pytest.mark.parametrize("answer_step,valid", [(6, True), (5, False), (None, False)])
def test_answers_can_share_one_click_step_without_individual_clicks(answer_step, valid):
    def entrance(step, click):
        return {"scope": "object", "presetClass": "entr", "click": click, "clickStep": step, "interactive": False}

    objects = [
        object_fact(17, "替换文字_选择题", paragraphs=["Choose."], animations=[entrance(5, True)]),
        object_fact(19, "替换文字_答案一", paragraphs=["We can share."], animations=[entrance(answer_step, True)]),
        object_fact(20, "替换文字_答案二", paragraphs=["We can listen."], animations=[entrance(answer_step, False)]),
    ]
    slide = slide_fact(objects, 6)
    prototype = compile_page(slide, recognized(objects, fields=[["content"], ["answer"], ["answer"]]), role="body")
    bindings = NativeBindings(templateId="shared-answer-step", name="同一步揭示答案", sourceSha256="c" * 64, prototypes=[prototype])
    report = validate_bindings(bindings, scan_fact([slide]))
    assert report["valid"] is valid, report
    assert all(slot.presentation == "answer-reveal" for slot in prototype.slots[1:])
    if not valid:
        assert any(issue["code"] == "answer_animation_order" for issue in report["issues"])


def test_more_than_three_images_and_two_answers_use_native_capacity():
    visuals = [LearningVisual(subject=f"主体 {index}") for index in range(4)]
    plan = PageTeachingPlan(mainTask="观察并选择", taskType="check", firstDisplay=InitialDisplayPlan(prompt="", content=["Choose."]), answerReveal=True, answerPlan=["First", "Second", "Third"], materials=visuals)
    activity = LearningActivity(kind="check", prompt="", content=["Choose."], answer=plan.answerPlan, materials=visuals)
    assert len(activity.materials) == 4 and len(activity.answer) == 3
    objects = [object_fact(index + 1, f"替换图片_图片{index + 1}", kind="image") for index in range(4)]
    page = compile_page(slide_fact(objects), recognized(objects), role="body")
    assert len(page.slots) == 4
    assert all(slot.maxItems == 1 for slot in page.slots)
    assert all(slot.imageAspectRatio == 2 for slot in page.slots)


@pytest.mark.parametrize("page_count", [4, 8, 20])
def test_all_middle_pages_share_selection_and_reuse_rules(page_count):
    slides, recognitions = [], []
    for number in range(1, 6):
        objs = [object_fact(1, "替换文字_目录" if number == 2 else "替换文字_正文")]
        slides.append(slide_fact(objs, number))
        recognitions.append(recognized(objs).model_dump())
    scanned = scan_fact(slides)
    binding = compile_bindings("named", "命名模板", scanned, recognitions)
    sequence, _ = ordered_native_sequence(binding, scanned, page_count, False)
    by_id = {page.id: page for page in binding.prototypes}
    selected_roles = [by_id[page.templatePageId].role for page in sequence]
    assert len(sequence) == page_count
    assert selected_roles[0] == "cover" and selected_roles[-1] == "ending"
    assert all(role == "body" for role in selected_roles[1:-1])
    assert sequence[0].cycle == sequence[-1].cycle == 0
    assert sequence[1].cycle == 1
    if page_count >= 8:
        assert [page.sourcePageNumber for page in sequence[1:-1]] == [2 + index % 3 for index in range(page_count - 2)]
        assert [page.cycle for page in sequence[1:-1]] == [index // 3 + 1 for index in range(page_count - 2)]
    else:
        assert [page.sourcePageNumber for page in sequence[1:-1]] == [2, 4]


def test_page_positions_control_roles_despite_misleading_or_missing_text():
    objects_by_page = [
        [object_fact(1, "替换文字_结束语", paragraphs=["谢谢观看"])],
        [object_fact(1, "替换文字_目录", paragraphs=["一、认识朋友", "二、课堂练习"])],
        [object_fact(1, "替换文字_内容", paragraphs=[""])],
        [object_fact(1, "固定_封面背景", kind="image")],
    ]
    scanned = scan_fact([slide_fact(objs, index + 1) for index, objs in enumerate(objects_by_page)])
    recognitions = [recognized(objs).model_dump() for objs in objects_by_page]
    binding = compile_bindings("positions", "按页序解析", scanned, recognitions)
    assert [page.role for page in binding.prototypes] == ["cover", "body", "body", "ending"]
    assert [page.activities for page in (binding.prototypes[0], binding.prototypes[-1])] == [["cover"], ["summary"]]
    assert not binding.prototypes[-1].slots
    assert len(binding.prototypes[-1].objects) == 1
    assert all("role" not in raw for raw in recognitions)
    for index, prototype in enumerate(binding.prototypes):
        assert recognition_context("按页序解析", scanned, index)["pageRole"] == prototype.role
    report = validate_bindings(binding, scanned)
    assert report["valid"], report["issues"]


@pytest.mark.parametrize("page_count", [0, 1, 2])
def test_incomplete_templates_fail_before_semantic_recognition(page_count):
    objs = [object_fact(1, "替换文字_内容")]
    scanned = scan_fact([slide_fact(objs, index + 1) for index in range(page_count)])
    with pytest.raises(AppError) as naming:
        validate_named_template(scanned)
    assert naming.value.code == "template_page_count"
    with pytest.raises(AppError) as binding:
        compile_bindings("incomplete", "不完整模板", scanned, [recognized(objs).model_dump() for _ in range(page_count)])
    assert binding.value.code == "template_page_count"


def test_binding_tampering_with_example_or_fixed_boundary_is_detected():
    objs = [object_fact(1, "替换文字_正文"), object_fact(2, "固定_背景", kind="image")]
    slide = slide_fact(objs)
    page = compile_page(slide, recognized(objs), role="body")
    binding = NativeBindings(templateId="named", name="模板", sourceSha256="c" * 64, prototypes=[page])
    page.slots[0].example.text = "被修改的示例"
    assert any(issue["code"] == "object_metadata" for issue in validate_bindings(binding, scan_fact([slide]))["issues"])
    page.objects[0].action = "clear"
    assert any(issue["code"] == "fixed_action" for issue in validate_bindings(binding, scan_fact([slide]))["issues"])


@pytest.mark.parametrize("notes_policy", [None, "clear", "keep"])
def test_native_scan_and_fill_preserve_named_background_and_transition(environment, notes_policy):
    _, settings = environment
    p = "http://schemas.openxmlformats.org/presentationml/2006/main"
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/><Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdOffice" Type="{r}/officeDocument" Target="ppt/presentation.xml"/></Relationships>',
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst><p:sldId id="256" r:id="rIdSlide"/></p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdSlide" Type="{r}/slide" Target="slides/slide1.xml"/></Relationships>',
        "ppt/slides/slide1.xml": f'<p:sld xmlns:p="{p}" xmlns:a="{a}" xmlns:r="{r}"><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/><p:pic><p:nvPicPr><p:cNvPr id="2" name="固定_页背景" descr="校园背景插画"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rIdImage"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="12192000" cy="6858000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic></p:spTree></p:cSld><p:transition spd="med"><p:fade/></p:transition></p:sld>',
        "ppt/slides/_rels/slide1.xml.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdImage" Type="{r}/image" Target="../media/background.png"/></Relationships>',
        "ppt/media/background.png": b"fixed embedded image bytes",
    }
    if notes_policy is not None:
        parts["ppt/_rels/presentation.xml.rels"] = parts["ppt/_rels/presentation.xml.rels"].replace("</Relationships>", f'<Relationship Id="rIdExtraNotes" Type="{r}/notesSlide" Target="notesSlides/notesSlide1.xml"/></Relationships>')
        parts["ppt/slides/_rels/slide1.xml.rels"] = parts["ppt/slides/_rels/slide1.xml.rels"].replace("</Relationships>", f'<Relationship Id="rIdNotes" Type="{r}/notesSlide" Target="../notesSlides/notesSlide1.xml"/></Relationships>')
        parts["ppt/notesSlides/notesSlide1.xml"] = f'<p:notes xmlns:p="{p}" xmlns:a="{a}"><p:cSld><p:spTree/></p:cSld></p:notes>'
        parts["ppt/notesSlides/_rels/notesSlide1.xml.rels"] = f'<Relationships xmlns="{rel}"><Relationship Id="rIdSlide" Type="{r}/slide" Target="../slides/slide1.xml"/></Relationships>'
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace("</Types>", '<Override PartName="/ppt/notesSlides/notesSlide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/></Types>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)
    original = buffer.getvalue()
    scanned = scan(original, settings)
    background = scanned["slides"][0]["objects"][0]
    assert background["name"] == "固定_页背景"
    assert background["exampleImages"][0]["part"] == "ppt/media/background.png"
    prototype = compile_page(scanned["slides"][0], recognized([background]), role="ending")
    if notes_policy is not None:
        prototype.notes = notes_policy
    bindings = NativeBindings(templateId="native", name="原生背景", sourceSha256=scanned["sourceSha256"], prototypes=[prototype])
    page = ClassroomDraftPage(heading="结束", activity=LearningActivity(kind="summary", prompt=""))
    blueprint = SimpleNamespace(prototype=prototype, pageId="p1", pageIndex=0, materials=[], teaching=SimpleNamespace(firstDisplay=SimpleNamespace(content=[]), answerPlan=[]))
    payload, preservation, _, _ = fill_native(original, bindings, scanned, SimpleNamespace(pages=[page]), [blueprint], None, settings)
    generated = Package(payload, settings)
    original_package = Package(original, settings)
    _, _, generated_part, result_root = generated.slides()[0]
    _, _, _, original_root = original_package.slides()[0]
    assert ET.tostring(first(result_root, "./p:transition")) == ET.tostring(first(original_root, "./p:transition"))
    assert generated.parts["ppt/media/background.png"] == parts["ppt/media/background.png"]
    assert preservation["unchangedObjectSha256"]
    assert "ppt/slides/slide1.xml" not in generated.parts
    assert "ppt/notesSlides/notesSlide1.xml" not in generated.parts
    assert not any(rel.get("Type", "").endswith("/notesSlide") for rel in generated.relationships("ppt/presentation.xml"))
    notes = generated.linked(generated_part, "notesSlide")
    if notes_policy == "keep":
        assert notes is not None
        assert generated.parts[notes] == parts["ppt/notesSlides/notesSlide1.xml"]
        assert generated.linked(notes, "slide") == generated_part
    else:
        assert notes is None


def embedded_media_template(kind, *, sound_alias=False):
    """Structural Office fixture; these tests never run a material service."""
    from PIL import Image
    from app.services.pptx.package import NS

    p, a, r, rel = (NS[key] for key in ("p", "a", "r", "rel"))
    p14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"
    extension = "mp4" if kind == "video" else "wav"
    image = io.BytesIO()
    Image.new("RGB", (20, 12), "green").save(image, "PNG")

    def picture(object_id, name, legacy, modern):
        return f'<p:pic><p:nvPicPr><p:cNvPr id="{object_id}" name="{name}"><a:hlinkClick action="ppaction://media"/></p:cNvPr><p:cNvPicPr/><p:nvPr><a:{kind}File r:link="{legacy}"/><p:extLst><p:ext uri="media"><p14:media r:embed="{modern}"/></p:ext></p:extLst></p:nvPr></p:nvPicPr><p:blipFill><a:blip r:embed="rIdPoster"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="1000000" y="1000000"/><a:ext cx="4000000" cy="2400000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'

    target = '<p:sndTgt r:embed="rIdSoundAlias"/>' if sound_alias else '<p:spTgt spid="2"/>'
    timing = f'<p:timing><p:tnLst><p:par><p:cTn id="1" nodeType="tmRoot"><p:childTnLst><p:seq><p:cTn id="2" nodeType="mainSeq"><p:childTnLst><p:par><p:cTn id="3"><p:childTnLst><p:{kind}><p:cMediaNode><p:cTn id="4" dur="indefinite"/><p:tgtEl>{target}</p:tgtEl></p:cMediaNode></p:{kind}></p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:seq></p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>'
    dynamic = picture("2", "替换视频_观察" if kind == "video" else "替换音频_音乐", "rIdLegacy", "rIdModern")
    fixed = picture("3", "固定_原有媒体", "rIdFixed", "rIdFixed")
    relations = f'<Relationship Id="rIdPoster" Type="{r}/image" Target="../media/poster.png"/><Relationship Id="rIdLegacy" Type="{r}/{kind}" Target="../media/example.{extension}"/><Relationship Id="rIdModern" Type="http://schemas.microsoft.com/office/2007/relationships/media" Target="../media/example.{extension}"/><Relationship Id="rIdFixed" Type="{r}/{kind}" Target="../media/example.{extension}"/>'
    if sound_alias:
        relations += f'<Relationship Id="rIdSoundAlias" Type="{r}/audio" Target="../media/example.{extension}"/>'
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{NS["ct"]}"><Default Extension="xml" ContentType="application/xml"/><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="png" ContentType="image/png"/><Default Extension="{extension}" ContentType="{kind}/{extension}"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdOffice" Type="{r}/officeDocument" Target="ppt/presentation.xml"/></Relationships>',
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst><p:sldId id="256" r:id="rIdSlide"/></p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdSlide" Type="{r}/slide" Target="slides/slide1.xml"/></Relationships>',
        "ppt/slides/slide1.xml": f'<p:sld xmlns:p="{p}" xmlns:a="{a}" xmlns:r="{r}" xmlns:p14="{p14}"><p:cSld><p:spTree>{dynamic}{fixed}</p:spTree></p:cSld><p:transition advTm="3000"><p:fade/></p:transition>{timing}</p:sld>',
        "ppt/slides/_rels/slide1.xml.rels": f'<Relationships xmlns="{rel}">{relations}</Relationships>',
        "ppt/media/poster.png": image.getvalue(),
        f"ppt/media/example.{extension}": b"embedded template media fixture",
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    return output.getvalue(), image.getvalue()


@pytest.mark.parametrize("kind", ["audio", "video"])
def test_real_media_embedding_preserves_fixed_shared_resource_and_timing(environment, kind):
    from app.core.identifiers import digest
    from app.core.storage import LocalStorage
    from app.repositories.models import Asset
    from app.schemas.assets import AssetRef, PreparedMedia
    from app.services.generation.regions import build_native_blueprint
    from app.services.pptx.package import objects

    app, settings = environment
    original, poster_bytes = embedded_media_template(kind)
    scanned = scan(original, settings)
    facts = scanned["slides"][0]["objects"]
    prototype = compile_page(scanned["slides"][0], recognized(facts, fields=[[kind], []]), role="body")
    bindings = NativeBindings(templateId="embedded", name="嵌入式媒体", sourceSha256=scanned["sourceSha256"], prototypes=[prototype])
    slot = prototype.slots[0]
    media_payload = b"actual retrieved material fixture"
    sha = digest(media_payload)
    storage = LocalStorage(settings.data_root)
    storage.publish(f"data/generated-assets/{sha}/source", media_payload)
    poster_sha = digest(poster_bytes)
    storage.publish(f"data/generated-assets/{poster_sha}/poster.png", poster_bytes)
    reference = AssetRef(id="actual-media", sha256=sha, mediaType="video/mp4" if kind == "video" else "audio/wav", source="应用回归夹具", license="验证", allowedUses=["display", "export"])
    poster = AssetRef(id="actual-poster", sha256=poster_sha, mediaType="image/png", source="应用回归夹具", license="验证", allowedUses=["display", "export"]) if kind == "video" else None
    requirement = {"kind": kind, "slotId": slot.id, "objectId": "2", "sourceIndex": 0, "purpose": "观察教学", "content": "A cat in a garden", "style": "soft classroom style", "targetDurationSeconds": 5, **({"audioMode": "music"} if kind == "audio" else {})}
    teaching = PageTeachingPlan(mainTask="认识花园场景", taskType="observe", firstDisplay={"prompt": ""}, answerReveal=False, media=[requirement])
    prepared = PreparedMedia(slotId=slot.id, objectId="2", kind=kind, sourceIndex=0, asset=reference, durationSeconds=5, width=1280 if kind == "video" else None, height=768 if kind == "video" else None, poster=poster)
    planned = SimpleNamespace(title="Garden", activityType="observe", teaching=teaching)
    blueprint = build_native_blueprint(planned, prototype, bindings, scanned, [], 0, media_planning=True, media_assets=[prepared])
    draft = SimpleNamespace(pages=[ClassroomDraftPage(heading="Garden", activity=LearningActivity(kind="observe", prompt=""))])
    with app.state.sessions() as db:
        db.add(Asset(id=reference.id, sha256=sha, media_type=reference.mediaType, storage_key=f"data/generated-assets/{sha}/source"))
        if poster:
            db.add(Asset(id=poster.id, sha256=poster_sha, media_type="image/png", storage_key=f"data/generated-assets/{poster_sha}/poster.png"))
        db.flush()
        payload, manifest, _, _ = fill_native(original, bindings, scanned, draft, [blueprint], db, settings)
    package = Package(payload, settings)
    source_root = Package(original, settings).slides()[0][3]
    output_root = package.slides()[0][3]
    record = manifest["media"][0]
    assert package.parts[record["mediaPart"]] == media_payload
    assert package.parts[f"ppt/media/example.{'mp4' if kind == 'video' else 'wav'}"] == b"embedded template media fixture"
    assert ET.tostring(first(source_root, "./p:timing")) == ET.tostring(first(output_root, "./p:timing"))
    assert ET.tostring(first(source_root, "./p:transition")) == ET.tostring(first(output_root, "./p:transition"))
    assert ET.tostring(objects(source_root)["3"], method="c14n") == ET.tostring(objects(output_root)["3"], method="c14n")
    assert record["objectId"] == "2" and record["mediaSha256"] == sha
    assert bool(record["poster"]) == (kind == "video")


def test_ambiguous_shared_sound_timeline_is_not_retargeted(environment, monkeypatch):
    from app.services.materials import native_media
    from app.services.pptx.media import replace_embedded_media
    from app.services.pptx.package import objects

    _, settings = environment
    original, _ = embedded_media_template("audio", sound_alias=True)
    package = Package(original, settings)
    _, _, part, root = package.slides()[0]
    monkeypatch.setattr(native_media, "media_bytes", lambda *args: b"retrieved audio")
    slot = SimpleNamespace(id="slot_2", kind="audio", target=SimpleNamespace(objectId="2"))
    prepared = SimpleNamespace(slotId="slot_2", objectId="2", kind="audio", asset=SimpleNamespace(mediaType="audio/wav", sha256="a" * 64))
    with pytest.raises(AppError) as failure:
        replace_embedded_media(package, part, root, objects(root)["2"], slot, prepared, None, settings)
    assert failure.value.code == "native_media_shared_playback"
    assert Package(original, settings).parts[part] == package.parts[part]


def test_browser_media_keeps_rotated_native_appearance_and_exposes_playback_controls(environment, monkeypatch):
    from app.services.courseware import views
    from app.services.pptx.package import encoded, objects

    _, settings = environment
    original, _ = embedded_media_template("video")
    package = Package(original, settings)
    _, _, part, root = package.slides()[0]
    first(objects(root)["3"], "./p:spPr/a:xfrm").set("rot", "1800000")
    package.parts[part] = encoded(root)
    payload = package.bytes()

    def background(derivative, configured, count):
        derived_root = Package(derivative, configured).slides()[0][3]
        assert "2" not in objects(derived_root)
        assert "3" in objects(derived_root)
        return {"pageKeys": ["data/native-previews/fixture/page-1.png"]}

    monkeypatch.setattr(views, "render_native", background)
    view = views._build_view(payload, settings)
    records = {item["id"]: item for item in view["pages"][0]["objects"]}
    assert records["2"]["inlineMedia"] is True
    assert records["3"]["inlineMedia"] is False
    assert records["2"]["kind"] == records["3"]["kind"] == "video"
    assert records["3"]["mediaFileSha256"] and records["3"]["playback"]
    assert Package(payload, settings).parts[part] == package.parts[part]
