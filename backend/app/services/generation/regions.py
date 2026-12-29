"""Allocate teaching values to verified native regions before content confirmation."""

import re

from app.core.errors import AppError
from app.core.identifiers import fingerprint
from app.schemas.generation import ClassroomDraftPage, LearningActivity
from app.schemas.native_planning import NativeBlueprint
from app.schemas.rich_text import NativeTextFormatting
from app.services.generation.teaching import validate_task
from app.services.generation.allocation import source_limits
from app.services.generation.media import duration_window, media_values, pending_requirements, validate_media_plan
from app.services.pptx.capacity import capacity, fits_text, text_usage
from app.services.pptx.layout import EMU_PER_POINT, bounds
from app.services.pptx.rich_text import validate_fragments


def sources(page, prepared):
    return {"heading": [page.heading], "task": [page.activity.prompt], "content": page.activity.content, "support": [page.activity.responseFrame] if page.activity.responseFrame else [], "answer": page.activity.answer, "image": prepared, "imageLabel": [p.visual.label for p in prepared]}


def teaching_values(planned):
    teaching = planned.teaching
    return {"heading": [planned.title], "task": [teaching.firstDisplay.prompt], "content": teaching.firstDisplay.content, "support": [teaching.firstDisplay.support] if teaching.firstDisplay.support else [], "answer": teaching.answerPlan, "image": teaching.materials, "imageLabel": [visual.label for visual in teaching.materials], **media_values(teaching)}


def requires_picture(text):
    return bool(re.search(r"看图|观察图(?:片|示|中)|根据图(?:片|示)|图中|look\s+at\s+(?:(?:the|this|these)\s+)?(?:pictures?|photos?|images?)", text, re.I))


def slot_items(slot, values):
    tokens = [(source.field, index) for source in slot.sources for index in range(source.start, min(len(values[source.field]), source.stop if source.stop is not None else len(values[source.field]))) if values[source.field][index]]
    return tokens, [values[field][index] for field, index in tokens]


def region_feedback(slot, obj, values, prototype=None):
    tokens, items = slot_items(slot, values)
    data = {"id": slot.id, "name": slot.name, "purpose": slot.purpose, "kind": slot.kind, "sources": [source.model_dump(exclude_none=True) for source in slot.sources], "required": slot.required, "minItems": slot.minItems, "maxItems": slot.maxItems, "distribution": slot.distribution, "separator": slot.separator, "allowParagraphChange": slot.allowParagraphChange, "paragraphCount": 1 if slot.target.paragraph is not None else len(obj["paragraphs"]), "currentSources": [{"field": field, "index": index, "value": value.model_dump(mode="json") if hasattr(value, "model_dump") else value} for (field, index), value in zip(tokens, items, strict=True)], "actualItemCount": len(items)}
    if slot.kind == "text":
        paragraphs = [slot.separator.join(items)] if slot.distribution == "join" and items else items
        cap = capacity(obj, slot)
        data.update(measurement="native-style-estimate", capacity=cap, currentParagraphs=paragraphs, usage=text_usage(paragraphs, cap))
    data.update(semanticHint=slot.semanticHint, example=slot.example.model_dump(mode="json"), readingOrder=slot.readingOrder, animations=slot.animations)
    data["sourceLimits"] = source_limits(slot, prototype)
    return data


def allocate(prototype, slide, values, page_index):
    values = dict(values)
    bound_fields = {source.field for slot in prototype.slots for source in slot.sources}
    # Titles remain useful outline metadata even on title-free native pages.
    # Every other nonempty value must still be allocated; no teaching content
    # is silently dropped to fit a template.
    if "heading" not in bound_fields:
        values["heading"] = []
    required = {(field, i) for field, items in values.items() for i, item in enumerate(items) if item}
    consumed, allocations, capacity_issues = set(), {}, []
    by_id = {o["id"]: o for o in slide["objects"]}
    for slot in prototype.slots:
        tokens, items = slot_items(slot, values)

        def fail(code, message, **details):
            raise AppError(422, code, message, pageIndex=page_index, slotId=slot.id, region=region_feedback(slot, by_id[slot.target.objectId], values, prototype), **details)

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
                capacity_issues.append({"code": "native_capacity", "message": "内容超过原生区域估算容量", "details": {
                    "pageIndex": page_index, "slotId": slot.id,
                    "region": region_feedback(slot, obj, values, prototype),
                    "sources": [f"{field}[{i}]" for field, i in tokens], "capacity": cap,
                }})
            allocations[slot.id] = text_items
        else:
            if len(items) > 1:
                fail("native_binding_failed", "一个原生媒体区域只能对应一项素材")
            allocations[slot.id] = items
    if consumed != required:
        raise AppError(422, "native_binding_failed", "原型没有完整覆盖本页教学内容", pageIndex=page_index, sources=[f"{field}[{i}]" for field, i in sorted(required - consumed)])
    if capacity_issues:
        first = capacity_issues[0]
        raise AppError(422, first["code"], first["message"], **first["details"], layoutIssues=capacity_issues)
    return allocations


def native_regions(prototype, scanned, *, media_planning=False):
    slide = next((s for s in scanned["slides"] if s["slideId"] == prototype.slideId), None)
    if slide is None:
        raise AppError(409, "native_template_page_missing", "选定的模板页不存在", templatePageId=prototype.id)
    objects_by_id = {obj["id"]: obj for obj in slide["objects"]}
    return {
        slot.id: {
            "name": slot.name, "purpose": slot.purpose, "kind": slot.kind,
            "semanticHint": slot.semanticHint, "example": slot.example.model_dump(mode="json"),
            "readingOrder": slot.readingOrder, "animations": slot.animations,
            **({"objectId": slot.target.objectId, "frameEmu": objects_by_id[slot.target.objectId]["frame"], "nativeMedia": slot.media.model_dump(mode="json") if slot.media else None, "targetDurationSeconds": duration_window(slot)} if media_planning else {}),
            "imageFit": slot.imageFit if slot.kind == "image" else None,
            "imageAspectRatio": slot.imageAspectRatio,
            "imageFrameEmu": objects_by_id[slot.target.objectId]["frame"] if slot.kind == "image" else None,
            "imageTrim": slot.imageTrim if slot.kind == "image" else None,
            "sources": [source.model_dump(exclude_none=True) for source in slot.sources],
            "sourceLimits": source_limits(slot, prototype),
            "presentation": slot.presentation, "required": slot.required,
            "minItems": slot.minItems, "empty": slot.empty,
            "distribution": slot.distribution, "separator": slot.separator,
            "allowParagraphChange": slot.allowParagraphChange,
            "paragraphCount": 1 if slot.target.paragraph is not None else len(objects_by_id[slot.target.objectId]["paragraphs"]),
            "allowLineBreaks": slot.target.run is None,
            **({"textStructure": {
                "targetParagraph": slot.target.paragraph, "targetRun": slot.target.run,
                "inheritParagraph": slot.inheritParagraph,
                "runCounts": objects_by_id[slot.target.objectId]["runCounts"],
                "uniformRuns": objects_by_id[slot.target.objectId]["uniformRuns"],
            }} if slot.kind == "text" and objects_by_id[slot.target.objectId].get("richText") else {}),
            **capacity(objects_by_id[slot.target.objectId], slot),
        }
        for slot in prototype.slots
    }


def validate_text_formatting(prototype, slide, allocations, formatting, page_index):
    slots = {slot.id: slot for slot in prototype.slots}
    observed = {obj["id"]: obj for obj in slide["objects"]}
    by_slot = {}
    for item in formatting or []:
        if item.slotId in by_slot or item.slotId not in slots or slots[item.slotId].kind != "text":
            raise AppError(422, "native_rich_text_structure", "格式分配须唯一对应本页真实文字区域", pageIndex=page_index, slotId=item.slotId, pageNumber=prototype.pageNumber)
        by_slot[item.slotId] = item
    for slot in prototype.slots:
        if slot.kind != "text":
            continue
        obj = observed[slot.target.objectId]
        items = allocations[slot.id]
        assigned = by_slot.get(slot.id)
        try:
            if assigned is None:
                if obj.get("richText") and items and items != obj["paragraphs"]:
                    raise AppError(422, "native_rich_text_required", "混合格式区域的新文字须提供 textFormatting 原生片段分配")
                continue
            if len(assigned.paragraphs) != len(items):
                raise AppError(422, "native_rich_text_structure", "格式段落数量与区域填写内容不一致", expected=len(items), actual=len(assigned.paragraphs))
            if slot.target.run is not None:
                raise AppError(422, "native_rich_text_structure", "局部 run 替换不能同时指定整段格式分配")
            for paragraph_index, (text, fragments) in enumerate(zip(items, assigned.paragraphs, strict=True)):
                source_index = slot.target.paragraph if slot.target.paragraph is not None else paragraph_index if len(items) == len(obj["paragraphs"]) else slot.inheritParagraph
                try:
                    if fragments is None:
                        if not obj["uniformRuns"][source_index] and text != obj["paragraphs"][source_index]:
                            raise AppError(422, "native_rich_text_required", "混合格式段落的新文字不能省略片段分配")
                        continue
                    validate_fragments(text, fragments, obj["runCounts"][source_index])
                except AppError as error:
                    error.details["paragraphIndex"] = paragraph_index
                    raise
        except AppError as error:
            error.details.update(pageIndex=page_index, pageNumber=prototype.pageNumber, slotId=slot.id, objectId=slot.target.objectId, objectName=slot.name)
            raise
    return by_slot


def blueprint_text_formatting(blueprint):
    return [NativeTextFormatting(slotId=slot_id, paragraphs=region["textFormatting"]) for slot_id, region in getattr(blueprint, "regions", {}).items() if "textFormatting" in region]


def validate_native_teaching(planned, prototype, scanned, index, text_formatting=None, *, media_planning=False):
    """Run the real allocator before retrieving assets or exposing an outline."""
    if planned.activityType not in prototype.activities:
        raise AppError(422, "native_template_activity", "选定的模板页不支持本页教学任务", pageIndex=index, templatePageId=prototype.id)
    teaching = planned.teaching
    if media_planning:
        validate_media_plan(teaching, prototype, index)
    if not teaching.materials and any(requires_picture(text) for text in (teaching.firstDisplay.prompt, *teaching.firstDisplay.content, teaching.firstDisplay.support)):
        raise AppError(422, "native_image_required", "本页要求看图，但没有规划可核对的教学图片", pageIndex=index)
    if teaching.contentKind != "text":
        raise AppError(422, "native_content_kind", "本原生填充执行器支持文字和教材图片；表格与公式动态填充尚未支持", pageIndex=index)
    preview = ClassroomDraftPage(heading=planned.title, activity=LearningActivity(kind=planned.activityType, prompt=teaching.firstDisplay.prompt, content=teaching.firstDisplay.content, responseFrame=teaching.firstDisplay.support, answer=teaching.answerPlan, materials=teaching.materials))
    slide = next(s for s in scanned["slides"] if s["slideId"] == prototype.slideId)
    values = teaching_values(planned)
    allocations = allocate(prototype, slide, values, index)
    validate_text_formatting(prototype, slide, allocations, text_formatting, index)
    for slot in prototype.slots:
        if not allocations[slot.id]:
            continue
        if any(source.field == "image" for source in slot.sources) and slot.presentation == "answer-reveal":
            raise AppError(422, "native_image_visibility", "教学图片必须在首次展示中出现，不能绑定为答案图片", pageIndex=index, slotId=slot.id)
        if any(source.field == "imageLabel" for source in slot.sources) and (slot.presentation == "answer-reveal") != (teaching.labelVisibility == "answer"):
            raise AppError(422, "native_label_visibility", "图片标签呈现与教学安排不一致", pageIndex=index, slotId=slot.id)
    validate_task(preview, index, teaching.materials, blueprint=planned, media_prototype=prototype if media_planning else None)
    return allocations


def build_native_blueprint(planned, prototype, bindings, scanned, prepared, index, text_formatting=None, *, media_planning=False, media_assets=()):
    validate_native_teaching(planned, prototype, scanned, index, text_formatting, media_planning=media_planning)
    expected = [visual.model_dump(exclude={"assetKey"}) for visual in planned.teaching.materials]
    actual = [item.visual.model_dump(exclude={"assetKey"}) for item in prepared]
    pending = pending_requirements(planned.teaching, prepared, index, media_assets) if media_planning else []
    if not media_planning and expected != actual:
        raise AppError(409, "native_material_plan_changed", "教材图片绑定与本页教学安排不一致", pageIndex=index)
    package_fingerprint = fingerprint({"sourceSha256": bindings.sourceSha256, "bindingsSha256": fingerprint(bindings.model_dump(mode="json"))})
    regions = native_regions(prototype, scanned, media_planning=media_planning)
    # Prompt-only limits are derived data, not part of persisted blueprints.
    # Keep confirmed preflights readable across this orchestration update.
    for region in regions.values():
        region.pop("sourceLimits", None)
        region.pop("textStructure", None)
    for item in text_formatting or []:
        regions[item.slotId]["textFormatting"] = item.model_dump(mode="json")["paragraphs"]
    return NativeBlueprint(pageId=f"p{index + 1}", pageIndex=index, title=planned.title, activityType=planned.activityType, teaching=planned.teaching, templateId=bindings.templateId, templateFingerprint=package_fingerprint, layoutId=prototype.id, prototype=prototype, regions=regions, materials=prepared, mediaPlanning=media_planning, pendingMedia=pending, mediaAssets=list(media_assets))


def native_evidence_plan(blueprint):
    return {"pageId": blueprint.pageId, "title": blueprint.title, "activityType": blueprint.activityType, "teaching": blueprint.teaching.model_dump(mode="json", exclude={"materials"}), "materials": [{"subject": p.visual.subject, "label": p.visual.label, "assetId": p.asset.id, "source": p.asset.source} for p in blueprint.materials]}


def validate_native_page(page, blueprint, scanned, *, preview_image_labels=None):
    if page.activity.content != blueprint.teaching.firstDisplay.content or page.activity.answer != blueprint.teaching.answerPlan:
        raise AppError(422, "page_plan_mismatch", "投屏文字与已确认且通过容量校验的教学安排不一致", pageId=blueprint.pageId, pageIndex=blueprint.pageIndex)
    slide = next(s for s in scanned["slides"] if s["slideId"] == blueprint.prototype.slideId)
    values = sources(page, blueprint.materials)
    if getattr(blueprint, "mediaPlanning", False):
        values.update(media_values(blueprint.teaching))
    if preview_image_labels is not None:
        values["imageLabel"] = preview_image_labels
    allocations = allocate(blueprint.prototype, slide, values, blueprint.pageIndex)
    validate_text_formatting(blueprint.prototype, slide, allocations, blueprint_text_formatting(blueprint), blueprint.pageIndex)
    return allocations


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
