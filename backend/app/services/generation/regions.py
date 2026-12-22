"""Allocate teaching values to verified native regions before content confirmation."""

import re

from app.core.errors import AppError
from app.core.identifiers import fingerprint
from app.schemas.generation import ClassroomDraftPage, LearningActivity
from app.schemas.native_planning import NativeBlueprint
from app.services.generation.teaching import validate_task
from app.services.pptx.capacity import capacity, fits_text, text_usage
from app.services.pptx.layout import EMU_PER_POINT, bounds


def sources(page, prepared):
    return {"heading": [page.heading], "task": [page.activity.prompt], "content": page.activity.content, "support": [page.activity.responseFrame] if page.activity.responseFrame else [], "answer": page.activity.answer, "image": prepared, "imageLabel": [p.visual.label for p in prepared]}


def teaching_values(planned):
    teaching = planned.teaching
    return {"heading": [planned.title], "task": [teaching.firstDisplay.prompt], "content": teaching.firstDisplay.content, "support": [teaching.firstDisplay.support] if teaching.firstDisplay.support else [], "answer": teaching.answerPlan, "image": teaching.materials, "imageLabel": [visual.label for visual in teaching.materials]}


def requires_picture(text):
    return bool(re.search(r"看图|观察图(?:片|示|中)|根据图(?:片|示)|图中|look\s+at\s+(?:(?:the|this|these)\s+)?(?:pictures?|photos?|images?)", text, re.I))


def slot_items(slot, values):
    tokens = [(source.field, index) for source in slot.sources for index in range(source.start, min(len(values[source.field]), source.stop if source.stop is not None else len(values[source.field]))) if values[source.field][index]]
    return tokens, [values[field][index] for field, index in tokens]


def region_feedback(slot, obj, values):
    tokens, items = slot_items(slot, values)
    data = {"id": slot.id, "name": slot.name, "purpose": slot.purpose, "kind": slot.kind, "sources": [source.model_dump(exclude_none=True) for source in slot.sources], "required": slot.required, "minItems": slot.minItems, "maxItems": slot.maxItems, "distribution": slot.distribution, "separator": slot.separator, "allowParagraphChange": slot.allowParagraphChange, "paragraphCount": 1 if slot.target.paragraph is not None else len(obj["paragraphs"]), "currentSources": [{"field": field, "index": index, "value": value.model_dump(mode="json") if hasattr(value, "model_dump") else value} for (field, index), value in zip(tokens, items, strict=True)], "actualItemCount": len(items)}
    if slot.kind == "text":
        paragraphs = [slot.separator.join(items)] if slot.distribution == "join" and items else items
        cap = capacity(obj, slot)
        data.update(measurement="native-style-estimate", capacity=cap, currentParagraphs=paragraphs, usage=text_usage(paragraphs, cap))
    return data


def allocate(prototype, slide, values, page_index):
    required = {(field, i) for field, items in values.items() for i, item in enumerate(items) if item}
    consumed, allocations = set(), {}
    by_id = {o["id"]: o for o in slide["objects"]}
    for slot in prototype.slots:
        tokens, items = slot_items(slot, values)

        def fail(code, message, **details):
            raise AppError(422, code, message, pageIndex=page_index, slotId=slot.id, region=region_feedback(slot, by_id[slot.target.objectId], values), **details)

        if consumed.intersection(tokens):
            fail("native_binding_failed", "教学内容被重复分配")
        consumed.update(tokens)
        if (slot.required or slot.empty == "reject") and not items or len(items) < slot.minItems or len(items) > slot.maxItems:
            fail("native_binding_failed", "槽位内容条数不符合约定", count=len(items))
        if slot.kind == "text":
            text_items = [slot.separator.join(items)] if slot.distribution == "join" and items else items
            if slot.distribution == "single" and len(items) > 1:
                fail("native_binding_failed", "单内容槽位收到多条内容")
            if slot.target.run is not None and any("\n" in item for item in text_items):
                fail("native_paragraph_structure", "文字片段填充不能新增换行")
            obj = by_id[slot.target.objectId]
            expected = 1 if slot.target.paragraph is not None else len(obj["paragraphs"])
            if items and not slot.allowParagraphChange and len(text_items) != expected:
                fail("native_paragraph_structure", "内容段落数量与原生段落结构不一致", expected=expected, actual=len(text_items))
            cap = capacity(obj, slot)
            if not fits_text(text_items, cap):
                fail("native_capacity", "内容超过原生区域估算容量", sources=[f"{field}[{i}]" for field, i in tokens], capacity=cap)
            allocations[slot.id] = text_items
        else:
            if len(items) > 1:
                fail("native_binding_failed", "一个原生图片区域只能放一张教材图片")
            allocations[slot.id] = items
    if consumed != required:
        raise AppError(422, "native_binding_failed", "原型没有完整覆盖本页教学内容", pageIndex=page_index, sources=[f"{field}[{i}]" for field, i in sorted(required - consumed)])
    return allocations


def native_regions(prototype, scanned):
    slide = next((s for s in scanned["slides"] if s["slideId"] == prototype.slideId), None)
    if slide is None:
        raise AppError(409, "native_template_page_missing", "选定的模板页不存在", templatePageId=prototype.id)
    objects_by_id = {obj["id"]: obj for obj in slide["objects"]}
    return {
        slot.id: {
            "name": slot.name, "purpose": slot.purpose, "kind": slot.kind,
            "sources": [source.model_dump(exclude_none=True) for source in slot.sources],
            "presentation": slot.presentation, "required": slot.required,
            "minItems": slot.minItems, "empty": slot.empty,
            "distribution": slot.distribution, "separator": slot.separator,
            "allowParagraphChange": slot.allowParagraphChange,
            "paragraphCount": 1 if slot.target.paragraph is not None else len(objects_by_id[slot.target.objectId]["paragraphs"]),
            "allowLineBreaks": slot.target.run is None,
            **capacity(objects_by_id[slot.target.objectId], slot),
        }
        for slot in prototype.slots
    }


def validate_native_teaching(planned, prototype, scanned, index):
    """Run the real allocator before retrieving assets or exposing an outline."""
    if not prototype.enabled or planned.activityType not in prototype.activities:
        raise AppError(422, "native_template_activity", "选定的模板页不支持本页教学任务", pageIndex=index, templatePageId=prototype.id)
    teaching = planned.teaching
    if not teaching.materials and requires_picture(teaching.firstDisplay.prompt):
        raise AppError(422, "native_image_required", "本页要求看图，但没有规划可核对的教学图片", pageIndex=index)
    if teaching.contentKind != "text":
        raise AppError(422, "native_content_kind", "本原生填充执行器支持文字和教材图片；表格与公式动态填充尚未支持", pageIndex=index)
    preview = ClassroomDraftPage(heading=planned.title, activity=LearningActivity(kind=planned.activityType, prompt=teaching.firstDisplay.prompt, content=teaching.firstDisplay.content, responseFrame=teaching.firstDisplay.support, answer=teaching.answerPlan, materials=teaching.materials))
    slide = next(s for s in scanned["slides"] if s["slideId"] == prototype.slideId)
    values = teaching_values(planned)
    allocations = allocate(prototype, slide, values, index)
    for slot in prototype.slots:
        if not allocations[slot.id]:
            continue
        if any(source.field == "image" for source in slot.sources) and slot.presentation == "answer-reveal":
            raise AppError(422, "native_image_visibility", "教学图片必须在首次展示中出现，不能绑定为答案图片", pageIndex=index, slotId=slot.id)
        if any(source.field == "imageLabel" for source in slot.sources) and (slot.presentation == "answer-reveal") != (teaching.labelVisibility == "answer"):
            raise AppError(422, "native_label_visibility", "图片标签呈现与教学安排不一致", pageIndex=index, slotId=slot.id)
    validate_task(preview, index, teaching.materials, blueprint=planned)
    return allocations


def build_native_blueprint(planned, prototype, bindings, scanned, prepared, index):
    validate_native_teaching(planned, prototype, scanned, index)
    expected = [visual.model_dump(exclude={"assetKey"}) for visual in planned.teaching.materials]
    actual = [item.visual.model_dump(exclude={"assetKey"}) for item in prepared]
    if expected != actual:
        raise AppError(409, "native_material_plan_changed", "教材图片绑定与本页教学安排不一致", pageIndex=index)
    package_fingerprint = fingerprint({"sourceSha256": bindings.sourceSha256, "bindingsSha256": fingerprint(bindings.model_dump(mode="json"))})
    return NativeBlueprint(pageId=f"p{index + 1}", pageIndex=index, title=planned.title, activityType=planned.activityType, teaching=planned.teaching, templateId=bindings.templateId, templateFingerprint=package_fingerprint, layoutId=prototype.id, prototype=prototype, regions=native_regions(prototype, scanned), materials=prepared)


def native_evidence_plan(blueprint):
    return {"pageId": blueprint.pageId, "title": blueprint.title, "activityType": blueprint.activityType, "teaching": blueprint.teaching.model_dump(mode="json", exclude={"materials"}), "materials": [{"subject": p.visual.subject, "label": p.visual.label, "assetId": p.asset.id, "source": p.asset.source} for p in blueprint.materials]}


def validate_native_page(page, blueprint, scanned):
    if page.activity.content != blueprint.teaching.firstDisplay.content or page.activity.answer != blueprint.teaching.answerPlan:
        raise AppError(422, "page_plan_mismatch", "投屏文字与已确认且通过容量校验的教学安排不一致", pageId=blueprint.pageId, pageIndex=blueprint.pageIndex)
    slide = next(s for s in scanned["slides"] if s["slideId"] == blueprint.prototype.slideId)
    return allocate(blueprint.prototype, slide, sources(page, blueprint.materials), blueprint.pageIndex)


def native_page_layout(prototype, scanned, allocations, images):
    slide = next(slide for slide in scanned["slides"] if slide["slideId"] == prototype.slideId)
    observed = {obj["id"]: obj for obj in slide["objects"]}
    regions = []
    for slot in prototype.slots:
        if not allocations[slot.id]:
            continue
        obj = observed[slot.target.objectId]
        regions.append({"slotId": slot.id, "objectId": obj["id"], "name": slot.name, "purpose": slot.purpose, "kind": slot.kind, "boundsPt": bounds(obj["frame"]), "texts": allocations[slot.id] if slot.kind == "text" else []})
    dynamic_ids = {slot.target.objectId for slot in prototype.slots}
    cleared_ids = {rule.target.objectId for rule in prototype.objects if rule.action == "clear"}
    separators = []
    for obj in slide["objects"]:
        frame = obj["frame"]
        if obj["id"] in dynamic_ids | cleared_ids or obj["hidden"] or obj["grouped"] or obj["text"].strip() or not frame or frame["rotation"]:
            continue
        if 0 <= frame["h"] <= 3 * EMU_PER_POINT and frame["w"] >= 24 * EMU_PER_POINT:
            separators.append({"objectId": obj["id"], "name": obj["name"], "boundsPt": bounds(frame)})
    return {"widthPt": scanned["widthEmu"] / EMU_PER_POINT, "heightPt": scanned["heightEmu"] / EMU_PER_POINT, "regions": regions, "separators": separators, "images": images}
