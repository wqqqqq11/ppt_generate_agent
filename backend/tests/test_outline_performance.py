from threading import Barrier, Lock
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.core.settings import Settings
from app.schemas.native_planning import NativePageTeaching, NativeRegionRepair
from app.schemas.native_template import NativeBindings, NativePrototype, NativeSlot, NativeSource, NativeTarget
from app.services.generation import page_drafts
from app.services.generation.allocation import execution_prototypes, source_limits
from app.services.generation.planning import _apply_region_repair
from app.services.model.diagnostics import ModelDiagnostics


def bindings():
    def slot(number, sources, maximum):
        return NativeSlot(id=f"slot_{number}", name=f"替换文字_区域{number}", purpose="教学正文", kind="text", target=NativeTarget(objectId=str(number), objectSha256="a" * 64), sources=[NativeSource(**source) for source in sources], maxItems=maximum)
    page = NativePrototype(id="prototype_256", name="练习", slideId="256", pageNumber=1, enabled=True, activities=["guided-practice"], slots=[
        slot(1, [{"field": "content", "start": 0, "stop": 1}], 1),
        slot(2, [{"field": "task", "start": 0, "stop": 1}, {"field": "content", "start": 1, "stop": 3}], 2),
        slot(3, [{"field": "content", "start": 3}], 2),
    ])
    return NativeBindings(templateId="fixture", name="课堂模板", sourceSha256="b" * 64, prototypes=[page])


def proposal(page_id="p1"):
    return NativePageTeaching.model_validate({"pageId": page_id, "title": "Make friends", "teaching": {"mainTask": "介绍朋友", "taskType": "practice", "firstDisplay": {"prompt": "Try with a friend.", "content": ["Hello!", "My name is Ann.", "Take turns."]}, "answerReveal": False}})


def test_shared_region_reserves_task_and_rebases_later_content_without_mutating_template():
    original = bindings()
    before = original.model_dump(mode="json")
    result = execution_prototypes(original)["prototype_256"]
    assert [(source.field, source.start, source.stop) for source in result.slots[1].sources] == [("task", 0, 1), ("content", 1, 2)]
    assert result.slots[2].sources[0].start == 2
    assert source_limits(result.slots[1], result)[1]["reservedItems"] == 1
    assert original.model_dump(mode="json") == before
    assert execution_prototypes(original)["prototype_256"] == result


def test_region_repair_splices_only_owned_content_and_rejects_sibling_index_changes():
    page = execution_prototypes(bindings())["prototype_256"]
    previous = proposal()
    repair = NativeRegionRepair.model_validate({"pageId": "p1", "regionId": "slot_2", "changes": [{"field": "content", "texts": ["My name is Ben."]}]})
    changed = _apply_region_repair(previous, repair, page, "slot_2")
    assert changed.teaching.firstDisplay.content == ["Hello!", "My name is Ben.", "Take turns."]
    assert previous.teaching.firstDisplay.content[1] == "My name is Ann."
    repair.changes[0].texts.append("Extra paragraph")
    with pytest.raises(AppError) as failure:
        _apply_region_repair(previous, repair, page, "slot_2")
    assert failure.value.code == "outline_repair_scope"


def test_known_display_field_aliases_are_lossless_but_conflicts_are_rejected():
    data = proposal().model_dump(mode="json")
    display = data["teaching"]["firstDisplay"]
    display["task"] = display.pop("prompt")
    display["answerReveal"] = data["teaching"].pop("answerReveal")
    assert NativePageTeaching.model_validate(data) == proposal()
    assert "task" in display  # The caller's evidence remains untouched.
    display["prompt"] = "Conflicting instruction"
    with pytest.raises(ValidationError):
        NativePageTeaching.model_validate(data)


def test_page_requests_have_bounded_parallelism_and_separate_diagnostics(monkeypatch, tmp_path):
    settings = Settings(_env_file=None, data_root=tmp_path, outline_page_concurrency=2)
    diagnostics = ModelDiagnostics(settings, "data/diagnostics/fixture")
    barrier, lock = Barrier(2), Lock()
    active = 0
    peak = 0

    def generate(settings, contract, prompt, context, **kwargs):
        nonlocal active, peak
        page_id = context["pagePlans"][0]["pageId"]
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            barrier.wait(timeout=3)
            kwargs["diagnostics"].records.append({"pageId": page_id})
            return proposal(page_id)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(page_drafts, "generate_json", generate)
    plans = [{"pageId": f"p{i}"} for i in range(1, 5)]
    pages = list(page_drafts.generate_page_drafts(plans, {}, "prompt", settings, SimpleNamespace(model="fixture", endpoint="fixture"), diagnostics, deadline=None, ensure_active=lambda: None))
    assert peak == 2
    assert {page.pageId for page in pages} == {plan["pageId"] for plan in plans}
    assert {record["pageId"] for record in diagnostics.records} == {page.pageId for page in pages}


def test_successful_page_is_yielded_before_later_failure_and_remaining_work_stops(monkeypatch, tmp_path):
    settings = Settings(_env_file=None, data_root=tmp_path, outline_page_concurrency=1)
    diagnostics = ModelDiagnostics(settings, "data/diagnostics/fixture")
    calls = []

    def generate(settings, contract, prompt, context, **kwargs):
        page_id = context["pagePlans"][0]["pageId"]
        calls.append(page_id)
        if page_id == "p2":
            raise AppError(502, "model_schema", "fixture failure")
        return proposal(page_id)

    monkeypatch.setattr(page_drafts, "generate_json", generate)
    pages = page_drafts.generate_page_drafts([{"pageId": f"p{i}"} for i in range(1, 4)], {}, "prompt", settings, SimpleNamespace(model="fixture", endpoint="fixture"), diagnostics, deadline=None, ensure_active=lambda: None)
    assert next(pages).pageId == "p1"
    with pytest.raises(AppError):
        next(pages)
    assert calls == ["p1", "p2"]
