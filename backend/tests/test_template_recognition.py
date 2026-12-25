"""Deterministic facts and scoped recognition repairs; no external model calls."""

import json
from copy import deepcopy

import pytest

from app.core.errors import AppError
from app.repositories.models import NativeTemplate
from app.schemas.template_recognition import ObjectRecognitionRepair, ObjectSemantics, PageRecognitionChoices
from app.services.pptx.scan import SCAN_VERSION
from app.services.templates import imports
from app.services.templates.bindings import bindings_for_prototypes, compile_page
from app.services.templates.recognition import complete_recognition, recognition_context
from app.services.templates.repairs import apply_repair, repair_context, repair_scope
from app.services.templates.validation import validate_bindings


def fact(number, name, *, kind="text", step=None, paragraphs=None):
    paragraphs = (paragraphs or ["Classroom example"]) if kind == "text" else []
    style = {"fontSizePt": 24, "lineHeightPt": 30, "paragraphAfterPt": 0,
             "marginsEmu": {key: 0 for key in ("lIns", "rIns", "tIns", "bIns")},
             "paragraphMarginsEmu": {key: 0 for key in ("marL", "marR", "indent")}}
    return {
        "id": str(number), "name": name, "sha256": "a" * 64, "kind": kind,
        "paragraphs": paragraphs, "text": "\n".join(paragraphs), "styles": [deepcopy(style) for _ in paragraphs],
        "frame": {"x": number * 100, "y": 0, "w": 5486400, "h": 2743200, "rotation": 0},
        "animations": [] if step is None else [{"scope": "object", "presetClass": "entr", "clickStep": step, "interactive": False, "click": True}],
        "hidden": False, "dynamicSupported": kind in {"text", "image"}, "mediaReplacementSupported": kind in {"audio", "video"},
        "limitations": [], "groupIds": [], "description": "原生示例描述", "exampleImages": [],
    }


def scanned(objects):
    return {"scannerVersion": SCAN_VERSION, "sourceSha256": "c" * 64, "widthEmu": 12192000, "heightEmu": 6858000,
            "slides": [{"slideId": str(256 + index), "pageNumber": index + 1, "objects": deepcopy(objects), "notes": "", "limitations": [], "transition": {}} for index in range(3)]}


def choices(*sources):
    return PageRecognitionChoices(name="课堂页", reason="对象语义", objects=[ObjectSemantics(objectIndex=index, sources=list(fields), readingOrder=index) for index, fields in enumerate(sources)])


def check(slide, proposed):
    prototype = compile_page(slide, complete_recognition(slide, proposed), role="body")
    return validate_bindings(bindings_for_prototypes("semantic", "课堂模板", "c" * 64, [prototype]), {"sourceSha256": "c" * 64, "slides": [slide]})


def test_compact_input_retains_constraints_but_not_resource_xml_or_hashes():
    text = fact(1, "替换文字_任务说明", paragraphs=["Read.", "Discuss."])
    text["styles"][1]["fontSizePt"] = 28
    audio = fact(2, "替换音频_歌曲", kind="audio")
    audio["mediaInfo"] = {"kind": "audio", "resources": [{"sha256": "resource-hash-sentinel", "part": "private-part-sentinel"}],
                          "playback": [{"kind": "audio", "timing": {"dur": "8000"}, "xml": "raw-xml-sentinel", "conditions": [], "context": []}]}
    source = scanned([text, audio, fact(3, "固定_装饰", kind="image")])
    original = deepcopy(source)
    context = recognition_context("课堂", source, 1)
    assert [obj["objectIndex"] for obj in context["objects"]] == [0, 1]
    assert [obj["objectIndex"] for obj in context["fixedObjects"]] == [2]
    policy = context["objects"][0]["constraints"]
    assert policy["minItems"] == 2 and not policy["allowParagraphChange"]
    assert "task" in policy["allowedSources"] and "task" not in policy["singleSources"]
    assert "answer" not in policy["allowedSources"]
    encoded = json.dumps(context, ensure_ascii=False)
    assert all(value not in encoded for value in ("resource-hash-sentinel", "private-part-sentinel", "raw-xml-sentinel"))
    assert context["objects"][1]["media"]["playback"][0]["timing"] == {"dur": "8000"}
    assert source == original


def test_server_hydrates_fixed_boundaries_and_binary_sources():
    slide = scanned([fact(1, "替换文字_内容"), fact(2, "替换图片_教学图", kind="image"), fact(3, "替换音频_歌曲", kind="audio"), fact(4, "固定_装饰", kind="image")])["slides"][1]
    proposed = choices(["content"], [], [])
    original = proposed.model_dump()
    result = complete_recognition(slide, proposed)
    assert [obj.usage for obj in result.objects] == ["dynamic", "dynamic", "dynamic", "fixed"]
    assert [obj.sources for obj in result.objects] == [["content"], ["image"], ["audio"], []]
    assert proposed.model_dump() == original


def test_answer_conflict_feedback_repairs_joint_sources_and_protects_other_objects():
    source = scanned([fact(1, "替换文字_问题", step=1), fact(2, "替换文字_答案", step=2), fact(3, "替换文字_独立正文")])
    slide = source["slides"][1]
    previous = choices(["answer"], ["content"], ["content"])
    report = check(slide, previous)
    issue = next(issue for issue in report["issues"] if issue["code"] == "answer_animation_order")
    assert issue["answerSteps"] == [1]
    assert issue["blockingObjects"] == [{"objectId": "2", "objectName": "替换文字_答案", "entranceSteps": [2]}]
    targets = repair_scope(slide, previous, {"issues": report["issues"]})
    assert targets == [0, 1]
    context = recognition_context("课堂", source, 1)
    assert context["objects"][0]["presentation"]["requiresRevealTogether"] == [1]
    request = repair_context(context, previous, targets, report)
    assert [obj["objectIndex"] for obj in request["objects"]] == [0, 1]
    assert [obj["objectIndex"] for obj in request["protectedObjects"]] == [2]
    corrected = apply_repair(slide, previous, ObjectRecognitionRepair(objects=choices(["content"], ["answer"]).objects), targets)
    assert corrected.objects[2] == previous.objects[2]
    assert corrected.name == previous.name and corrected.reason == previous.reason
    assert previous.objects[0].sources == ["answer"]
    assert check(slide, corrected)["valid"]


def test_multiline_task_error_reports_native_count_and_only_repairs_that_object():
    text = fact(1, "替换文字_任务说明", paragraphs=["Read.", "Discuss."])
    text["styles"][1]["fontSizePt"] = 28
    slide = scanned([text, fact(2, "替换文字_独立正文")])["slides"][1]
    previous = choices(["task"], ["content"])
    report = check(slide, previous)
    issue = next(issue for issue in report["issues"] if issue["code"] == "paragraph_capacity")
    assert (issue["requiredItems"], issue["maxItems"]) == (2, 1)
    assert repair_scope(slide, previous, report) == [0]
    repaired = apply_repair(slide, previous, ObjectRecognitionRepair(objects=[ObjectSemantics(objectIndex=0, sources=["content"], readingOrder=0)]), [0])
    assert repaired.objects[1] == previous.objects[1]
    assert check(slide, repaired)["valid"]


@pytest.mark.parametrize("mode,code", [("scope", "template_recognition_repair_scope"), ("same", "template_recognition_repair_no_progress"), ("unresolved", "template_recognition_unresolved")])
def test_invalid_or_unproductive_repairs_never_change_the_previous_record(mode, code):
    slide = scanned([fact(1, "替换文字_内容"), fact(2, "替换文字_其他")])["slides"][1]
    previous = choices(["task"], ["content"])
    evidence = previous.model_dump()
    patch = ObjectRecognitionRepair(unresolvedReason="原生顺序无法同时满足语义和揭示约束") if mode == "unresolved" else ObjectRecognitionRepair(objects=[previous.objects[1 if mode == "scope" else 0]])
    with pytest.raises(AppError) as rejected:
        apply_repair(slide, previous, patch, [0])
    assert rejected.value.code == code
    assert previous.model_dump() == evidence


def seed_import(app, source):
    with app.state.sessions() as db:
        db.add(NativeTemplate(id="semantic-import", name="课堂", status="queued", etag="c" * 64, source_key="data/native-templates/semantic-import/source/template.pptx", source_sha256="c" * 64,
                              scan=source, bindings=None, active_input=None, report={"stage": "binding", "completedPages": 0, "recognitions": [], "phaseAttempts": {}}, import_attempt=0))
        db.commit()


def test_import_resumes_with_object_patch_and_persists_complete_successful_page(environment, monkeypatch):
    app, settings = environment
    source = scanned([fact(1, "替换文字_问题", step=1), fact(2, "替换文字_答案", step=2), fact(3, "替换文字_独立正文"), fact(4, "固定_装饰", kind="image")])
    seed_import(app, source)
    monkeypatch.setattr(imports, "read_source", lambda *_: b"retained source fixture")
    calls = []

    def model(settings, contract, prompt, context, **kwargs):
        calls.append(contract)
        assert "reasoning_effort" not in kwargs
        if contract is PageRecognitionChoices:
            return choices(["answer"], ["content"], ["content"])
        assert contract is ObjectRecognitionRepair
        assert context["repair"]["editableObjectIndices"] == [0, 1]
        return ObjectRecognitionRepair(objects=choices(["content"], ["answer"]).objects)

    monkeypatch.setattr(imports, "generate_json", model)
    assert imports.run_template_import("semantic-import", settings, app.state.sessions)
    with app.state.sessions() as db:
        row = db.get(NativeTemplate, "semantic-import")
        assert row.report["completedPages"] == 0
        assert row.report["pendingRepair"]["objectIndices"] == [0, 1]
    assert imports.run_template_import("semantic-import", settings, app.state.sessions)
    with app.state.sessions() as db:
        row = db.get(NativeTemplate, "semantic-import")
        assert row.report["completedPages"] == 1
        assert "pendingRepair" not in row.report
        saved = row.report["recognitions"][0]
        assert [obj["usage"] for obj in saved["objects"]] == ["dynamic", "dynamic", "dynamic", "fixed"]
        assert saved["objects"][2]["sources"] == ["content"]
        assert row.scan == source
    assert calls == [PageRecognitionChoices, ObjectRecognitionRepair]


def test_physical_capacity_failure_does_not_request_model_retries(environment, monkeypatch):
    app, settings = environment
    text = fact(1, "替换文字_过小区域")
    text["frame"]["h"] = 100
    seed_import(app, scanned([text]))
    monkeypatch.setattr(imports, "read_source", lambda *_: b"retained source fixture")

    def forbidden(*args, **kwargs):
        raise AssertionError("结构容量不足不能通过模型重试修复")

    monkeypatch.setattr(imports, "generate_json", forbidden)
    assert not imports.run_template_import("semantic-import", settings, app.state.sessions)
    with app.state.sessions() as db:
        row = db.get(NativeTemplate, "semantic-import")
        assert row.status == "failed" and row.report["error"]["code"] == "template_text_capacity"
