"""Plan native teaching and media requirements with resumable layout preflight."""

import copy
import hashlib
import io
import json
import logging

from PIL import Image
from pydantic import ValidationError

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.prompts.outline import SELECT_PAGES
from app.prompts.teaching import PLAN_TEACHING, REPAIR_PAGE_REGIONS, REPAIR_REGION, REPAIR_TEACHING
from app.repositories.models import Asset
from app.schemas.assets import AssetRef, PreparedVisual
from app.schemas.generation import ClassroomOutline, ClassroomPlannedPage
from app.schemas.native_planning import (
    NativeLessonSelection,
    NativeLessonPlan,
    NativeOutlinePreflight,
    NativePageTeaching,
    NativePageTeachingDraft,
    NativePageRegionRepair,
    NativeRegionRepair,
)
from app.services.generation.teaching import resolve_visual
from app.core.identifiers import fingerprint
from app.services.model.client import MODEL_CONTEXT_MAX_BYTES, generate_json, model_context_bytes
from app.services.generation.regions import blueprint_text_formatting, build_native_blueprint, build_validated_native_blueprint, native_regions, region_feedback, requires_picture, slot_items, teaching_values, validate_native_teaching
from app.services.generation.assembly import render_native_page
from app.services.generation.allocation import ALLOCATION_POLICY, execution_prototypes
from app.services.generation.page_drafts import generate_page_draft
from app.services.generation.page_constraints import page_output_contract, page_region_output_contract, page_rules, region_output_contract
from app.services.generation.page_pipeline import run_page_pipeline
from app.services.generation.media import pending_media, require_materials_ready, validate_generated_audio, validate_media_activity, validate_media_intents
from app.services.pptx.layout import LAYOUT_POLICY
from app.services.generation.sequence import ordered_native_sequence
from app.services.textbooks.catalog import GRADES, SUBJECTS
from app.services.textbooks.retrieval import retrieve_planned_visuals
from app.services.templates.diagnostics import log_template_failure
from app.services.materials.native_media import media_bytes

logger = logging.getLogger("ppt_agent.generation.planning")
PLANNING_SCHEMA = "native-outline/4"
MAX_PAGE_REPAIRS = 3
GEOMETRY_REPAIRABLE = {"native_capacity", "native_text_overflow", "native_text_overlap", "native_text_unmeasurable"}
RICH_TEXT_REPAIRABLE = {"native_rich_text_required", "native_rich_text_structure", "native_rich_text_reference", "native_rich_text_mismatch"}
REPAIRABLE = {
    "native_binding_failed", "native_capacity", "native_paragraph_structure",
    "native_image_visibility", "native_label_visibility",
    "draft_invalid", "outline_teaching_invalid", "page_plan_mismatch",
    "template_material_unbound", "native_material_source",
    "native_image_required", "native_media_plan", "native_media_duration",
    "outline_repair_scope", "outline_repair_invalid",
    "native_text_overflow", "native_text_overlap", "native_text_unmeasurable", "native_image_empty",
} | RICH_TEXT_REPAIRABLE


def needs_native_plan(job):
    state = job.native_planning or {}
    validated = state.get("validatedInput") or {}
    return not (
        state.get("schemaVersion") == PLANNING_SCHEMA
        and state.get("allocationPolicy") == ALLOCATION_POLICY
        and state.get("layoutPolicy") == LAYOUT_POLICY
        and state.get("templateFingerprint") == (job.template_input or {}).get("packageFingerprint")
        and validated.get("outlineHash") == fingerprint(job.plan)
        and validated.get("key")
        and validated.get("sha256")
        and len(state.get("sequence", [])) == job.request.get("pageCount")
        and job.plan
    )


def _page_contract(prototype, scanned):
    return {
        "templatePageId": prototype.id, "name": prototype.name,
        "role": prototype.role, "roleReason": prototype.roleReason,
        "transition": prototype.transition,
        "fixedObjects": [{"name": obj.name, "semanticHint": obj.semanticHint, "example": obj.example.model_dump(mode="json"), "objectId": obj.target.objectId, "media": obj.media.model_dump(mode="json") if obj.media else None} for obj in prototype.objects],
        "sourcePageNumber": prototype.pageNumber, "activities": prototype.activities,
        "contentKinds": ["text"], "regions": native_regions(prototype, scanned),
    }


def _catalogue(contracts):
    result = []
    for contract in contracts.values():
        result.append({
            "id": contract["templatePageId"], "name": contract["name"],
            "role": contract["role"], "roleReason": contract["roleReason"],
            "fixedObjects": contract["fixedObjects"],
            "sourcePageNumber": contract["sourcePageNumber"], "activities": contract["activities"],
            "regions": [{"regionId": region_id, **{key: value for key, value in region.items() if key != "textStructure"}} for region_id, region in contract["regions"].items()],
            "answerReveal": any(region["presentation"] == "answer-reveal" for region in contract["regions"].values()),
        })
    return result


def _bind_intents(lesson, sequence):
    if [page.pageId for page in lesson.pages] != [page.pageId for page in sequence]:
        raise AppError(422, "native_template_sequence", "教学任务页数或顺序与固定序列不一致", expected=[page.pageId for page in sequence], actual=[page.pageId for page in lesson.pages])
    return NativeLessonSelection.model_validate({**lesson.model_dump(mode="json", exclude={"pages"}), "pages": [{**page.model_dump(mode="json"), "templatePageId": assignment.templatePageId} for page, assignment in zip(lesson.pages, sequence, strict=True)]})


def _validate_selection(selection, request, textbook, prototypes, sequence, *, contracts=None):
    if len(selection.pages) != request.pageCount:
        raise AppError(422, "page_count", "模板选页数量与指定课件页数不一致")
    if textbook:
        subject = SUBJECTS.get(textbook["subject"], textbook["subject"])
        grade = GRADES.get(textbook["grade"], textbook["grade"])
        if subject not in selection.subject or grade not in selection.grade:
            raise AppError(422, "plan_textbook_mismatch", "大纲的学科或年级与所选教材不一致")
    for index, page in enumerate(selection.pages):
        if page.pageId != sequence[index].pageId or page.templatePageId != sequence[index].templatePageId:
            raise AppError(422, "native_template_sequence", "教学编排改变了服务端已固定的模板页顺序", pageIndex=index, expected=sequence[index].templatePageId, actual=page.templatePageId)
        prototype = prototypes.get(page.templatePageId)
        if prototype is None or page.activityType not in prototype.activities:
            raise AppError(422, "native_template_selection", "所选模板页不存在或不支持本页教学任务", pageIndex=index, templatePageId=page.templatePageId)
        if 0 < index < request.pageCount - 1 and page.activityType in {"cover", "summary"}:
            raise AppError(422, "native_template_sequence", "正文序列中不能插入封面或总结", pageIndex=index)
        if not any(slot.kind == "image" for slot in prototype.slots) and any(requires_picture(text) for text in (page.mainTask, page.summary, page.studentAction)):
            raise AppError(422, "native_intent_image", "本页没有图片区域，应在这页安排文字任务，将看图任务统筹到序列中的图文页", pageIndex=index, templatePageId=prototype.id)
        validate_media_intents(page.mediaUses, prototype, index)
        validate_media_activity([page.mainTask, page.summary, page.studentAction], page.mediaUses, prototype, index)
        if page.mediaUses and not selection.mediaStyle:
            raise AppError(422, "native_media_plan", "全课媒体规划须明确统一素材风格", pageIndex=index)
        if contracts is not None:
            page_rules({"pageId": page.pageId, "brief": page.model_dump(mode="json"), "contract": contracts[page.templatePageId]})


def _assemble(choice, proposal, index):
    if proposal.pageId != f"p{index + 1}":
        raise AppError(422, "page_plan_mismatch", "教学安排返回了其他页面", pageIndex=index)
    if proposal.teaching.mainTask != choice.mainTask:
        raise AppError(422, "page_plan_mismatch", "教学安排改变了已选页面的主要学习任务", pageIndex=index, mainTask=choice.mainTask)
    if choice.mediaUses or proposal.teaching.media:
        expected = {item.slotId: (item.kind, item.objectId, item.sourceIndex, item.purpose) for item in choice.mediaUses}
        actual = {item.slotId: (item.kind, item.objectId, item.sourceIndex, item.purpose) for item in proposal.teaching.media}
        if actual != expected:
            slot_id = next((key for key in expected.keys() | actual.keys() if expected.get(key) != actual.get(key)), None)
            raise AppError(422, "native_media_plan", "逐页填写改变了全课已规划的媒体用途或对象绑定", pageIndex=index, slotId=slot_id)
    try:
        return ClassroomPlannedPage.model_validate({
            **choice.model_dump(exclude={"pageId", "templatePageId", "mainTask", "knowledgePoints", "mediaUses"}),
            "title": proposal.title, "teaching": proposal.teaching.model_dump(mode="json"),
        })
    except ValidationError as error:
        raise AppError(422, "outline_teaching_invalid", "逐页教学安排未通过课堂规则", pageIndex=index, issues=error.errors(include_input=False, include_context=False, include_url=False)) from error


def _read_asset(ref, db, settings):
    asset = db.get(Asset, ref["id"])
    if asset is None or asset.sha256 != ref["sha256"] or asset.media_type != ref["mediaType"]:
        raise AppError(409, "native_asset_missing", "教材图片登记与本轮素材快照不一致")
    if not {"display", "export"}.issubset(ref["allowedUses"]):
        raise AppError(422, "native_asset_use", "教材图片不允许显示或导出")
    try:
        payload = LocalStorage(settings.data_root).path(asset.storage_key).read_bytes()
    except OSError as error:
        raise AppError(409, "native_asset_missing", "教材图片原件缺失，请恢复受管素材后重试") from error
    if hashlib.sha256(payload).hexdigest() != ref["sha256"]:
        raise AppError(409, "asset_hash_mismatch", "教材图片完整性校验失败")
    try:
        with Image.open(io.BytesIO(payload)) as image:
            return image.size
    except (OSError, ValueError) as error:
        raise AppError(422, "native_asset_invalid", "教材图片无法读取") from error


def _prepare_visuals(planned, index, materials, textbook, settings, sessions):
    visuals = [visual.model_copy(deep=True) for visual in planned.teaching.materials]
    invalid_source = next((position for position, visual in enumerate(visuals) if textbook and visual.imageBlockId), None)
    if invalid_source is not None:
        raise AppError(422, "native_material_source", "教材配图需从本轮单元检索，不填写上传图片标识", pageIndex=index, imageIndex=invalid_source)
    available = {block["id"]: (material, block) for material in materials for block in material.parsed["blocks"]}
    report, choices, prepared = [], None, []
    with sessions() as db:
        if textbook and visuals and textbook.get("images"):
            choices, report = retrieve_planned_visuals(db, [visuals], textbook, settings)
            report = [{**record, "pageIndex": index} for record in report]
        elif textbook:
            choices = {}
        for image_index, visual in enumerate(visuals):
            ref = resolve_visual(visual, available, choices)
            if ref is None:
                if visual.imageBlockId:
                    raise AppError(422, "native_material_source", "所选上传图片不属于本轮可用资料", pageIndex=index, imageIndex=image_index)
                if image_index < len(report):
                    report[image_index].update(imageIndex=image_index, status="pending-generation")
                else:
                    report.append({"pageIndex": index, "imageIndex": image_index, "query": f"{visual.subject}. {visual.query}".strip(), "score": None, "assetId": None, "status": "pending-generation"})
                continue
            width, height = _read_asset(ref, db, settings)
            prepared.append(PreparedVisual(visual=visual, asset=AssetRef.model_validate({key: value for key, value in ref.items() if key not in {"width", "height"}}), width=width, height=height, sourceIndex=image_index))
            if image_index < len(report):
                report[image_index].update(imageIndex=image_index, status="available")
            else:
                report.append({"pageIndex": index, "imageIndex": image_index, "assetId": ref["id"], "status": "available"})
    return prepared, report


def require_current_planning(state):
    if state and (state.get("schemaVersion") != PLANNING_SCHEMA or state.get("allocationPolicy") != ALLOCATION_POLICY):
        raise AppError(409, "native_outline_version", "此任务使用已停用的大纲版本或分配策略，请新建任务重新生成；原任务记录已保留")


def _initial_state(job, pair):
    previous = copy.deepcopy(job.native_planning)
    require_current_planning(previous)
    if previous:
        if previous.get("templateFingerprint") != pair or previous.get("layoutPolicy") != LAYOUT_POLICY:
            raise AppError(409, "native_outline_input_changed", "教学安排检查点与固定模板不一致，请新建任务")
        return previous
    return {"schemaVersion": PLANNING_SCHEMA, "layoutPolicy": LAYOUT_POLICY, "allocationPolicy": ALLOCATION_POLICY, "templateFingerprint": pair, "drafts": {}, "pages": {}, "layoutValidation": {}, "imageRetrieval": {}, "failures": [], "repairCounts": {}}


def _regions_report(prototype, scanned, proposal):
    slide = next(slide for slide in scanned["slides"] if slide["slideId"] == prototype.slideId)
    objects = {obj["id"]: obj for obj in slide["objects"]}
    values = teaching_values(proposal)
    return {slot.id: region_feedback(slot, objects[slot.target.objectId], values, prototype) for slot in prototype.slots}


def _projection(slot, values):
    tokens, items = slot_items(slot, values)
    result = []
    for (field, index), item in zip(tokens, items, strict=True):
        value = item.model_dump(mode="json", exclude={"label"} if field == "image" else set()) if hasattr(item, "model_dump") else item
        result.append((field, index, value))
    for item in values.get("mediaRequirements", []):
        if item.slotId == slot.id:
            result.append(("media", slot.id, item.model_dump(mode="json")))
    return result


def _region_repair_data(previous, repair, prototype, region_id, data, *, expected_intents=None):
    def invalid(message, **details):
        raise AppError(422, "outline_repair_scope", message, slotId=region_id, **details)
    if repair.pageId != previous.pageId or repair.regionId != region_id:
        invalid("局部修复返回了其他页面或区域")
    slot = next(slot for slot in prototype.slots if slot.id == region_id)
    allowed = {source.field for source in slot.sources}
    teaching = data["teaching"]

    def replace_region(field, current, replacements):
        slices = [source for source in slot.sources if source.field == field]
        if len(slices) != 1:
            invalid("局部来源必须唯一对应一个区域切片", field=field)
        source = slices[0]
        stop = min(source.stop, len(current)) if source.stop is not None else len(current)
        if source.start > len(current):
            invalid("局部来源存在未分配位置，需重新规划本页", field=field)
        later = any(other.id != region_id and any(item.field == field and (item.stop is None or item.stop > stop) for item in other.sources) for other in prototype.slots)
        if later and len(replacements) != stop - source.start:
            invalid("局部内容条数必须保持其他区域的索引", field=field, expected=stop - source.start, actual=len(replacements))
        if source.stop is not None and len(replacements) > source.stop - source.start:
            invalid("局部内容超过区域来源条数", field=field, expected=source.stop - source.start, actual=len(replacements))
        return current[:source.start] + replacements + current[stop:]
    if repair.textFormatting is not None:
        if repair.textFormatting.slotId != region_id:
            invalid("局部格式修复返回了其他区域")
        data["textFormatting"] = [item for item in data.get("textFormatting", []) if item["slotId"] != region_id] + [repair.textFormatting.model_dump(mode="json")]
    # Labels refer to the resulting images, regardless of model output order.
    for change in sorted(repair.changes, key=lambda item: item.field == "imageLabel"):
        if change.field not in allowed:
            invalid("局部修复修改了出错区域以外的来源", field=change.field, allowedFields=sorted(allowed))
        if change.field in {"heading", "task", "support"}:
            if len(change.texts) > 1 or change.field != "support" and len(change.texts) != 1:
                invalid("标题、任务和支架只能填写一条文字", field=change.field)
            value = change.texts[0] if change.texts else ""
            if change.field == "heading":
                data["title"] = value
            else:
                teaching["firstDisplay"]["prompt" if change.field == "task" else "support"] = value
        elif change.field == "content":
            teaching["firstDisplay"]["content"] = replace_region("content", teaching["firstDisplay"]["content"], change.texts)
        elif change.field == "answer":
            teaching["answerPlan"] = replace_region("answer", teaching["answerPlan"], change.texts)
        elif change.field == "image":
            if change.images or not change.media:
                teaching["materials"] = replace_region("image", teaching["materials"], [item.model_dump(mode="json") for item in change.images])
        elif change.field == "imageLabel":
            labels = replace_region("imageLabel", [image["label"] for image in teaching["materials"]], change.texts)
            if len(labels) != len(teaching["materials"]):
                invalid("图片标签必须与本区域图片逐项对应")
            for image, label in zip(teaching["materials"], labels, strict=True):
                image["label"] = label
        if change.media:
            for item in change.media:
                previous_media = next((entry for entry in teaching.get("media", []) if entry["slotId"] == region_id), None)
                intent = next((entry for entry in expected_intents or [] if entry.slotId == region_id), None)
                expected = (region_id, intent.kind, intent.objectId, intent.sourceIndex, intent.purpose) if intent is not None else (region_id, previous_media["kind"], previous_media["objectId"], previous_media["sourceIndex"], previous_media["purpose"]) if previous_media is not None else None
                if (item.slotId, item.kind, item.objectId, item.sourceIndex, item.purpose) != expected or (item.kind, item.objectId, item.sourceIndex) != (slot.kind, slot.target.objectId, slot.sources[0].start):
                    invalid("局部修复不能改变全课媒体用途或对象绑定")
            teaching["media"] = [entry for entry in teaching.get("media", []) if entry["slotId"] != region_id] + [entry.model_dump(mode="json") for entry in change.media]
    return data


def _apply_region_repairs(previous, patches, prototype, region_ids, *, expected_intents=None, issues=()):
    """Merge into a private copy and validate the whole candidate exactly once."""
    allowed = set(region_ids)
    patched = {patch.regionId for patch in patches}
    first = region_ids[0]

    def invalid(message, **details):
        raise AppError(422, "outline_repair_scope", message, slotId=first, repairRegionIds=region_ids, **details)

    if not patches or len(patched) != len(patches) or not patched <= allowed:
        invalid("区域补丁必须唯一且只能覆盖本轮允许的区域")
    slots = {slot.id: slot for slot in prototype.slots}
    if not allowed <= slots.keys():
        invalid("区域补丁引用了本页不存在的区域")
    # A tail may change length, but every earlier slice keeps its indices.
    # Reject ambiguous ownership before modifying the private candidate.
    slices = []
    for region_id in patched:
        for source in slots[region_id].sources:
            stop = source.stop if source.stop is not None else float("inf")
            if any(field == source.field and min(stop, end) > max(source.start, start) for field, start, end in slices):
                invalid("批量修复的来源切片存在重叠", field=source.field)
            slices.append((source.field, source.start, stop))
    data = previous.model_dump(mode="json")
    for patch in patches:
        _region_repair_data(previous, patch, prototype, patch.regionId, data, expected_intents=expected_intents)
    try:
        proposal = NativePageTeaching.model_validate(data)
    except ValidationError as error:
        raise AppError(422, "outline_repair_invalid", "局部重设计不符合教学内容结构", slotId=first, repairRegionIds=region_ids, issues=error.errors(include_input=False, include_context=False, include_url=False)) from error
    before, after = teaching_values(previous), teaching_values(proposal)
    before["mediaRequirements"], after["mediaRequirements"] = previous.teaching.media, proposal.teaching.media
    for other in prototype.slots:
        if other.id not in patched and _projection(other, before) != _projection(other, after):
            invalid("局部修复影响了已保留区域的内容或来源索引", affectedRegionId=other.id)
    changed = {region_id for region_id in patched if _projection(slots[region_id], before) != _projection(slots[region_id], after)
        or [item for item in previous.textFormatting if item.slotId == region_id] != [item for item in proposal.textFormatting if item.slotId == region_id]}
    for issue in issues:
        details = issue["details"]
        if not changed.intersection({details.get("slotId"), details.get("affectedRegionId")}):
            invalid("批量补丁遗漏了已知问题涉及的区域", unresolvedIssue=issue)
    if proposal == previous:
        raise AppError(422, "outline_repair_invalid", "本次局部修复未改变出错区域的内容", slotId=first, repairRegionIds=region_ids)
    return proposal


def _apply_region_repair(previous, repair, prototype, region_id, *, expected_intents=None):
    return _apply_region_repairs(previous, [repair], prototype, [region_id], expected_intents=expected_intents)


def _repair_failure(index, prototype, error, records, regions, count):
    region = regions.get(error.details.get("slotId"), {})
    label = region.get("purpose") or region.get("name") or "教学安排"
    usage = region.get("usage") or {}
    reason = error.message
    if usage.get("fits") is False and usage.get("requiredLines") is not None:
        reason = f"按原生样式估算需要 {usage['requiredLines']} 行，可用 {usage['availableLines']} 行；所需高度 {usage['requiredHeightPt']:.1f} pt，可用 {usage['availableHeightPt']:.1f} pt"
    return AppError(422, "outline_template_mismatch", f"第 {index + 1} 页「{label}」经 {count} 轮自动修复后仍未满足要求：{reason}", pageIndex=index, templatePageId=prototype.id, failure=records[-1], repairCount=count, regions=regions, repairHistory=records)


def _failure_summary(record):
    details = record["details"]
    summary = {key: details[key] for key in ("slotId", "objectName", "paragraphIndex", "runIndex", "availableRuns", "sources", "field", "allowedFields", "affectedRegionId", "expected", "actual", "count", "issues", "imageIndex", "subject", "retrieval", "durationWindow", "measurement", "allowedBoundsPt", "renderedBoundsPt", "overflowPt", "obstacle", "obstacleBoundsPt", "lineCountEstimate", "layoutIssues", "layoutMeasurements", "layoutProgress", "repairRegionIds", "repairIssues", "unresolvedIssue") if key in details}
    if details.get("region", {}).get("usage"):
        summary["usage"] = details["region"]["usage"]
    # Keep full evidence in the checkpoint, but do not repeat complete region
    # contracts and text formatting inside every issue in the model context.
    for field in ("layoutIssues", "repairIssues"):
        if field in summary:
            summary[field] = [{"code": issue["code"], "message": issue["message"], "details": {
                **{key: value for key, value in issue["details"].items() if key != "region" and key != "capacity"},
                **({"usage": issue["details"]["region"]["usage"]} if issue["details"].get("region", {}).get("usage") else {}),
            }} for issue in summary[field]]
    if "layoutMeasurements" in summary:
        targets = {region_id for issue in details.get("layoutIssues", []) for region_id in (issue["details"].get("slotId"), issue["details"].get("affectedRegionId"))}
        summary["layoutMeasurements"] = [item for item in summary["layoutMeasurements"] if item["slotId"] in targets]
    return {"code": record["code"], "message": record["message"], "round": record["round"], "details": summary}


def _geometry_issues(error):
    issues = error.details.get("layoutIssues") or error.details.get("repairIssues")
    if issues:
        return issues if all(issue["code"] in GEOMETRY_REPAIRABLE for issue in issues) else []
    if error.code in GEOMETRY_REPAIRABLE:
        return [{"code": error.code, "message": error.message, "details": error.details}]
    return []


def _repair_region_ids(error, regions):
    requested = error.details.get("repairRegionIds")
    if requested:
        return list(dict.fromkeys(requested)) if all(region_id in regions for region_id in requested) else []
    issues = _geometry_issues(error)
    if not issues:
        return []
    targets = list(dict.fromkeys(region_id for issue in issues for region_id in
        (issue["details"].get("slotId"), issue["details"].get("affectedRegionId")) if region_id is not None))
    return targets if targets and all(region_id in regions for region_id in targets) else []


def _same_layout(first, second):
    """Diagnostic comparison only; does not change any acceptance threshold."""
    if isinstance(first, (float, int)) and isinstance(second, (float, int)):
        return abs(first - second) <= .1
    if isinstance(first, dict) and isinstance(second, dict):
        return first.keys() == second.keys() and all(_same_layout(value, second[key]) for key, value in first.items())
    if isinstance(first, list) and isinstance(second, list):
        return len(first) == len(second) and all(_same_layout(a, b) for a, b in zip(first, second, strict=True))
    return first == second


def _layout_progress(failures, issues, measurements):
    history = [record for record in reversed(failures) if record["details"].get("layoutIssues")]
    if not history:
        return []
    capacity_only = bool(issues) and all(issue["code"] == "native_capacity" for issue in issues)
    # An intervening capacity failure has no new native measurement. Compare
    # the next render to the last render, not to that estimate-only failure.
    previous = next((record for record in history if
        all(issue["code"] == "native_capacity" for issue in record["details"]["layoutIssues"]) == capacity_only), history[0])

    def snapshot(items, reports):
        result = {report["slotId"]: {key: report[key] for key in ("renderedBoundsPt", "allowedBoundsPt", "overflowPt", "lineCountEstimate") if key in report} for report in reports}
        signatures = {}
        for issue in items:
            details = issue["details"]
            signature = {key: details[key] for key in ("slotId", "affectedRegionId", "obstacle", "text") if key in details}
            signature["code"] = issue["code"]
            if issue["code"] == "native_text_overflow":
                # Shorter wording can change the width while retaining exactly
                # the same excessive line. Compare the failing dimensions.
                signature["overflowPt"] = details["overflowPt"]
            elif issue["code"] == "native_text_overlap":
                actual = details.get("renderedBoundsPt")
                obstacle = details.get("obstacleBoundsPt") or details.get("obstacle", {}).get("boundsPt")
                if actual is not None and obstacle is not None:
                    signature["intersectionPt"] = [max(actual[0], obstacle[0]), max(actual[1], obstacle[1]), min(actual[2], obstacle[2]), min(actual[3], obstacle[3])]
            elif issue["code"] == "native_capacity":
                usage = details.get("region", {}).get("usage", {})
                signature["usage"] = {key: usage.get(key) for key in ("requiredLines", "requiredHeightPt", "excessLines", "excessHeightPt")}
            for region_id in (details.get("slotId"), details.get("affectedRegionId")):
                if region_id:
                    signatures.setdefault(region_id, []).append(signature)
            if issue["code"] == "native_capacity":
                result[details["slotId"]] = {"usage": details.get("region", {}).get("usage", {})}
        return result, signatures

    before, old_issues = snapshot(previous["details"]["layoutIssues"], previous["details"].get("layoutMeasurements", []))
    after, new_issues = snapshot(issues, measurements)
    # Capacity checks have not reached the renderer. Absence of a native issue
    # at this point does not prove that a previously measured problem is fixed.
    progress = []
    for region_id in dict.fromkeys([*old_issues, *new_issues]):
        if region_id not in new_issues:
            status = "not-measured" if capacity_only else "resolved"
        elif region_id not in old_issues:
            status = "new"
        elif _same_layout(old_issues[region_id], new_issues[region_id]):
            status = "unchanged"
        else:
            status = "changed"
        progress.append({"regionId": region_id, "status": status, "previous": before.get(region_id), "current": after.get(region_id)})
    return progress


def _repair_context(base_context, page_plan, proposal, failures, regions, region_id, repair_attempt, *, region_ids=None):
    plan = copy.deepcopy(page_plan)
    protected = []
    current = regions
    targets = region_ids or ([region_id] if region_id is not None else [])
    if targets:
        plan["contract"]["regions"] = {key: plan["contract"]["regions"][key] for key in targets}
        current = {key: regions[key] for key in targets}
        protected = [{"regionId": key, "purpose": region["purpose"], "sources": region["sources"], "currentSources": [{"field": item["field"], "index": item["index"]} for item in region["currentSources"]]} for key, region in regions.items() if key not in targets]
    progress = next((record["details"]["layoutProgress"] for record in reversed(failures) if record["details"].get("layoutProgress")), [])
    failure = _failure_summary(failures[-1])
    if failure["details"].get("repairIssues") and not failure["details"].get("layoutIssues"):
        failure["details"]["layoutIssues"] = failure["details"]["repairIssues"]
    history = []
    for record in failures[-(MAX_PAGE_REPAIRS + 1):]:
        item = _failure_summary(record)
        # The current issue list and before/after measurements are already in
        # repair. Retain historical failures without duplicating all reports.
        item["details"].pop("layoutMeasurements", None)
        item["details"].pop("layoutProgress", None)
        history.append(item)
    return {
        **base_context, "pagePlans": [plan], "previousTeaching": proposal.model_dump(mode="json"),
        "repair": {**failure, "pageId": proposal.pageId, "regionId": region_id, "regionIds": targets, "round": repair_attempt, "maxRounds": MAX_PAGE_REPAIRS,
            "strategy": {"measurements": progress, "unchangedRegionIds": [item["regionId"] for item in progress if item["status"] == "unchanged" and item["regionId"] in targets],
                "instruction": "无进展区域须改变表达组织和实际行数，结合冲突双方处理；不能仅同义改写或重分配格式。保留知识点、原生字号、区域和首次显隐。"}},
        "regions": current, "protectedRegions": protected,
        "validationHistory": history,
    }


PAGE_STATE_FIELDS = ("drafts", "pages", "layoutValidation", "imageRetrieval", "repairCounts")


def _page_state(state, page_id):
    """Give a worker only its own recoverable state, never another page's data."""
    result = {field: {page_id: copy.deepcopy(state[field][page_id])} if page_id in state[field] else {} for field in PAGE_STATE_FIELDS}
    result["failures"] = [copy.deepcopy(record) for record in state["failures"] if record["pageId"] == page_id]
    return result


def _merge_page_checkpoint(state, page_id, page_state):
    """Called only by the coordinator before the lease-guarded DB checkpoint."""
    for field in PAGE_STATE_FIELDS:
        if page_id in page_state[field]:
            state[field][page_id] = page_state[field][page_id]
        else:
            state[field].pop(page_id, None)
    state["failures"] = sorted(
        [record for record in state["failures"] if record["pageId"] != page_id] + page_state["failures"],
        key=lambda record: (record.get("pageIndex", 0), record.get("attempt", 0), record.get("round", 0)),
    )
    repairing = state.setdefault("repairingPages", {})
    if page_state.get("repairing"):
        repairing[page_id] = page_state["repairing"]
    else:
        repairing.pop(page_id, None)
    if repairing:
        state["repairing"] = min(repairing.values(), key=lambda record: record["pageNumber"])
    else:
        state.pop("repairing", None)


def _plan_native_page(work, diagnostics, checkpoint, *, job, base_context, materials, textbook, pptx, bindings, scanned, settings, sessions, deadline, ensure_active):
    """Complete one page in order while siblings independently progress."""
    index, choice, page_plan = work["index"], work["choice"], work["plan"]
    page_id, state, prototype = work["pageId"], work["state"], work["prototype"]
    if page_id not in state["drafts"]:
        output_contract = work["outputContract"]
        proposal = generate_page_draft(page_plan, base_context, PLAN_TEACHING, settings, job, diagnostics, deadline=deadline, ensure_active=ensure_active, output_contract=output_contract)
        state["drafts"][page_id] = proposal.model_dump(mode="json")
        checkpoint(state, "teaching-planning")
    proposal = NativePageTeaching.model_validate(state["drafts"][page_id])
    page_failures = [record for record in state["failures"] if record["pageId"] == page_id]
    last_error = None
    for repair_attempt in range(MAX_PAGE_REPAIRS + 1):
        ensure_active()
        try:
            if repair_attempt:
                regions = _regions_report(prototype, scanned, proposal)
                region_id = last_error.details.get("slotId")
                regional = region_id in regions and (last_error.code in {"native_capacity", "native_paragraph_structure", "native_binding_failed", "template_material_unbound", "native_material_source", "native_media_plan", "native_media_duration", "outline_repair_scope", "outline_repair_invalid", "native_text_overflow", "native_text_overlap", "native_text_unmeasurable", "native_image_empty"} or last_error.code in RICH_TEXT_REPAIRABLE)
                region_ids = _repair_region_ids(last_error, regions) if regional else []
                if regional and not region_ids:
                    region_ids = [region_id]
                if region_ids:
                    region_id = region_ids[0]
                geometry_issues = _geometry_issues(last_error)
                target = regions[region_id] if regional else None
                region_name = f"{len(region_ids)} 个教学区域" if len(region_ids) > 1 else (target.get("purpose") or target["name"]) if target else "教学安排"
                state["repairing"] = {"pageId": page_id, "pageNumber": index + 1, "regionId": region_id if regional else None, "regionIds": region_ids, "regionName": region_name, "round": repair_attempt, "maxRounds": MAX_PAGE_REPAIRS}
                state["repairCounts"][page_id] = state["repairCounts"].get(page_id, 0) + 1
                checkpoint(state, "outline-repair")
                logger.warning("outline_region_repair page_id=%s region_id=%s region_ids=%s round=%s code=%s issue_count=%s", page_id, region_id, region_ids, repair_attempt, last_error.code, len(geometry_issues))
                repair_context = _repair_context(base_context, page_plan, proposal, page_failures, regions, region_id if regional else None, repair_attempt, region_ids=region_ids)
                try:
                    if regional and len(region_ids) > 1:
                        output_contract = page_region_output_contract(page_plan, base_context, proposal, region_ids)
                        patch = generate_json(settings, NativePageRegionRepair, REPAIR_PAGE_REGIONS, repair_context, model=job.model, endpoint=job.endpoint, deadline=deadline, diagnostics=diagnostics, reasoning_effort=settings.llm_filling_reasoning_effort or None, output_contract=output_contract)
                        if patch.pageId != proposal.pageId:
                            raise AppError(422, "outline_repair_scope", "批量修复返回了其他页面", slotId=region_id)
                        proposal = _apply_region_repairs(proposal, patch.patches, prototype, region_ids, expected_intents=choice.mediaUses, issues=geometry_issues)
                    elif regional:
                        output_contract = region_output_contract(page_plan, base_context, proposal, region_id)
                        patch = generate_json(settings, NativeRegionRepair, REPAIR_REGION, repair_context, model=job.model, endpoint=job.endpoint, deadline=deadline, diagnostics=diagnostics, reasoning_effort=settings.llm_filling_reasoning_effort or None, output_contract=output_contract)
                        proposal = _apply_region_repair(proposal, patch, prototype, region_id, expected_intents=choice.mediaUses)
                    else:
                        output_contract = page_output_contract(page_plan, base_context)
                        proposal = generate_json(settings, NativePageTeachingDraft, REPAIR_TEACHING, repair_context, model=job.model, endpoint=job.endpoint, deadline=deadline, diagnostics=diagnostics, reasoning_effort=settings.llm_filling_reasoning_effort or None, output_contract=output_contract)
                except AppError as repair_error:
                    repair_error.details.setdefault("pageFailure", {key: page_failures[-1][key] for key in ("pageId", "code", "message")})
                    if regional:
                        repair_error.details.setdefault("slotId", region_id)
                        repair_error.details["repairRegionIds"] = region_ids
                        if geometry_issues:
                            repair_error.details["repairIssues"] = geometry_issues
                    raise
                state["drafts"][page_id] = proposal.model_dump(mode="json")
                state["pages"].pop(page_id, None)
                state["layoutValidation"].pop(page_id, None)
                checkpoint(state, "outline-validation")
            validate_generated_audio(proposal.teaching, index)
            planned = _assemble(choice, proposal, index)
            validate_native_teaching(planned, prototype, scanned, index, proposal.textFormatting)
            cached = state["pages"].get(page_id)
            if cached:
                prepared = [PreparedVisual.model_validate(item) for item in cached["materials"]]
                records = state["imageRetrieval"].get(page_id, [])
                with sessions() as db:
                    for item in prepared:
                        _read_asset(item.reference(), db, settings)
            else:
                prepared, records = _prepare_visuals(planned, index, materials, textbook, settings, sessions)
            blueprint = build_validated_native_blueprint(planned, prototype, bindings, scanned, prepared, index, proposal.textFormatting)
            blueprint_hash = fingerprint(blueprint.model_dump(mode="json"))
            validation = state["layoutValidation"].get(page_id)
            if not validation or validation["blueprintHash"] != blueprint_hash or validation["layoutPolicy"] != LAYOUT_POLICY:
                checkpoint(state, "outline-rendering")
                with sessions() as db:
                    rendered = render_native_page(pptx, bindings, scanned, blueprint, db, settings, deadline=deadline)
                ensure_active()
                measurements = [report for layout in rendered.get("layout", []) for report in layout.get("textRegions", [])]
                progress = _layout_progress(page_failures, [], measurements)
                if progress:
                    rendered["repairProgress"] = progress
                    logger.info("outline_geometry_progress page_id=%s result=passed progress=%s", page_id, json.dumps(progress, ensure_ascii=False))
                state["layoutValidation"][page_id] = {"pageId": page_id, "blueprintHash": blueprint_hash, "layoutPolicy": LAYOUT_POLICY, "render": rendered}
            state["pages"][page_id] = blueprint.model_dump(mode="json")
            state["imageRetrieval"][page_id] = records
            state.pop("repairing", None)
            checkpoint(state, "outline-validation")
            return planned, blueprint
        except AppError as error:
            error.details.setdefault("pageId", page_id)
            error.details.setdefault("pageIndex", index)
            error.details.setdefault("templatePageId", prototype.id)
            image_index = error.details.get("imageIndex")
            if image_index is not None and "slotId" not in error.details:
                slot = next((slot for slot in prototype.slots if any(source.field == "image" and source.start <= image_index < (source.stop if source.stop is not None else 20) for source in slot.sources)), None)
                if slot:
                    error.details["slotId"] = slot.id
            if error.details.get("layoutIssues"):
                error.details["proposalHash"] = fingerprint(proposal.model_dump(mode="json"))
                error.details["layoutProgress"] = _layout_progress(page_failures, error.details["layoutIssues"], error.details.get("layoutMeasurements", []))
                logger.warning("outline_geometry_progress page_id=%s issue_count=%s progress=%s", page_id, len(error.details["layoutIssues"]), json.dumps(error.details["layoutProgress"], ensure_ascii=False))
            log_template_failure(bindings.templateId, "outline-validation", job.attempt, {"code": error.code, "message": error.message, "details": {**error.details, "pageNumber": prototype.pageNumber, "outputPageNumber": index + 1}}, scanned)
            record = {"pageId": page_id, "pageIndex": index, "templatePageId": prototype.id, "round": repair_attempt, "attempt": job.attempt, "code": error.code, "message": error.message, "details": error.details}
            state["failures"].append(record)
            page_failures.append(record)
            last_error = error
            checkpoint(state, "outline-repair")
            # Source integrity/configuration failures cannot be repaired by a model.
            if error.code not in REPAIRABLE or any(issue["code"] not in REPAIRABLE for issue in error.details.get("layoutIssues", [])):
                raise
            if repair_attempt >= MAX_PAGE_REPAIRS:
                raise _repair_failure(index, prototype, error, page_failures, _regions_report(prototype, scanned, proposal), repair_attempt) from error


def plan_native_outline(job, request, context, materials, textbook, pptx, bindings, scanned, settings, sessions, *, deadline, diagnostics, ensure_active, checkpoint):
    pair = job.template_input["packageFingerprint"]
    state = _initial_state(job, pair)
    prototypes = execution_prototypes(bindings)
    upload_images = [{"imageBlockId": block["id"], "description": block["text"]} for material in materials for block in material.parsed["blocks"] if block["type"] == "image"]
    sources = {"textbookImagesAvailable": bool(textbook and textbook.get("images")), "uploadedImages": upload_images, "imagePolicy": "local-first-then-pending-generation", "audioCapabilities": ["speech", "dialogue"], "lyricsRequired": True, "lyricsRequiredFor": ["speech", "dialogue"], "instrumentalAvailable": False, "ttsAvailable": True, "assetGenerationConnected": bool(settings.asset_mcp_url)}
    sequence = ordered_native_sequence(bindings, scanned, request.pageCount)
    packed_sequence = [page.model_dump(mode="json") for page in sequence]
    if state.get("sequence") and state["sequence"] != packed_sequence:
        raise AppError(409, "native_outline_input_changed", "已固定的模板页序列与本轮输入不一致，未重新绑定")
    state.update(sequence=packed_sequence, sequencePolicy="source-order")
    selected = {page.templatePageId for page in sequence}
    contracts = {key: _page_contract(page, scanned) for key, page in prototypes.items() if key in selected}
    checkpoint(state, "template-selection")
    if not state.get("selection"):
        selection_context = {**context, "orderedPages": packed_sequence, "templateRequirements": _catalogue(contracts), "materialSources": sources}
        for selection_attempt in range(MAX_PAGE_REPAIRS + 1):
            ensure_active()
            lesson = generate_json(settings, NativeLessonPlan, SELECT_PAGES, selection_context, model=job.model, endpoint=job.endpoint, deadline=deadline, diagnostics=diagnostics)
            try:
                selection = _bind_intents(lesson, sequence)
                _validate_selection(selection, request, textbook, prototypes, sequence, contracts=contracts)
                break
            except AppError as error:
                if selection_attempt >= MAX_PAGE_REPAIRS:
                    raise
                selection_context["repair"] = {"code": error.code, "message": error.message, "details": error.details, "previousPlan": lesson.model_dump(mode="json")}
        state["selection"] = selection.model_dump(mode="json")
        logger.info("template_pages_selected page_count=%s template_id=%s", len(selection.pages), bindings.templateId)
        checkpoint(state, "teaching-planning")
    else:
        selection = NativeLessonSelection.model_validate(state["selection"])
        _validate_selection(selection, request, textbook, prototypes, sequence, contracts=contracts)

    base_context = {**context, "lesson": selection.model_dump(mode="json", exclude={"pages"}), "lessonPages": [{"pageId": page.pageId, "stageIndex": page.stageIndex, "mainTask": page.mainTask, "knowledgePoints": page.knowledgePoints, "mediaUses": [item.model_dump(mode="json") for item in page.mediaUses]} for page in selection.pages], "materialSources": sources}
    page_plans = [{"pageId": f"p{index + 1}", "brief": page.model_dump(mode="json"), "contract": contracts[page.templatePageId]} for index, page in enumerate(selection.pages)]
    missing = [plan for plan in page_plans if plan["pageId"] not in state["drafts"]]
    output_contracts = {plan["pageId"]: page_output_contract(plan, base_context) for plan in missing}
    for plan in missing:
        if model_context_bytes(output_contracts[plan["pageId"]], {**base_context, "pagePlans": [plan]}) > MODEL_CONTEXT_MAX_BYTES:
            raise AppError(422, "context_limit", "单页原生区域及教材超过模型上下文预算", pageId=plan["pageId"])
    if missing:
        checkpoint(state, "teaching-planning")

    # Capture all worker inputs before concurrent checkpoints start mutating state.
    state.pop("repairing", None)
    state["repairingPages"] = {}
    work = [{"pageId": plan["pageId"], "index": index, "choice": selection.pages[index].model_copy(deep=True), "plan": copy.deepcopy(plan), "prototype": prototypes[selection.pages[index].templatePageId].model_copy(deep=True), "state": _page_state(state, plan["pageId"]), "outputContract": output_contracts.get(plan["pageId"])} for index, plan in enumerate(page_plans)]

    def process_page(item, child, publish):
        return _plan_native_page(item, child, publish, job=job, base_context=base_context, materials=materials, textbook=textbook, pptx=pptx, bindings=bindings, scanned=scanned, settings=settings, sessions=sessions, deadline=deadline, ensure_active=ensure_active)

    def save_page(item, page_state, stage):
        _merge_page_checkpoint(state, item["pageId"], page_state)
        checkpoint(state, stage)

    results = {}
    for item, result in run_page_pipeline(work, settings, diagnostics, process_page, ensure_active=ensure_active, checkpoint=save_page):
        results[item["pageId"]] = result
    planned_pages = [results[plan["pageId"]][0] for plan in page_plans]
    blueprints = [results[plan["pageId"]][1] for plan in page_plans]
    for field in PAGE_STATE_FIELDS:
        state[field] = {plan["pageId"]: state[field][plan["pageId"]] for plan in page_plans if plan["pageId"] in state[field]}
    state.pop("repairingPages", None)
    outline = ClassroomOutline.model_validate({**selection.model_dump(mode="json", exclude={"pages"}), "pages": [page.model_dump(mode="json") for page in planned_pages]})
    preflight = NativeOutlinePreflight(schemaVersion=state["schemaVersion"], templateFingerprint=pair, outlineHash=fingerprint(outline.model_dump(mode="json")), sequence=sequence, pages=blueprints, layoutValidation=[state["layoutValidation"][page.pageId] for page in blueprints], imageRetrieval=[record for records in state["imageRetrieval"].values() for record in records])
    payload = preflight.model_dump_json().encode()
    digest = hashlib.sha256(payload).hexdigest()
    key = f"data/generations/{job.id}/outline-inputs/{digest}.json"
    LocalStorage(settings.data_root).publish(key, payload)
    state["validatedInput"] = {"key": key, "sha256": digest, "outlineHash": preflight.outlineHash}
    state["pendingMedia"] = pending_media(preflight)
    state["mediaBindings"] = [{"pageId": page.pageId, "slotId": slot.id, "objectId": slot.target.objectId, "objectName": slot.name, "kind": slot.kind} for page in blueprints for slot in page.prototype.slots if slot.kind in {"image", "audio", "video"}]
    checkpoint(state, "outline-validation")
    return outline, state


def load_native_preflight(job, bindings, scanned, settings, db, *, require_assets=True):
    require_current_planning(job.native_planning)
    if needs_native_plan(job):
        raise AppError(409, "native_outline_required", "大纲尚未完成模板匹配，请先重新规划并确认")
    saved = job.native_planning["validatedInput"]
    try:
        payload = LocalStorage(settings.data_root).path(saved["key"]).read_bytes()
        if hashlib.sha256(payload).hexdigest() != saved["sha256"]:
            raise AppError(409, "native_outline_changed", "已校验教学安排文件的指纹不一致")
        preflight = NativeOutlinePreflight.model_validate_json(payload)
        outline = ClassroomOutline.model_validate(job.plan)
    except (OSError, ValueError, ValidationError) as error:
        raise AppError(409, "native_outline_missing", "已校验教学安排文件缺失或损坏，请恢复受管数据", errorType=type(error).__name__) from error
    if preflight.schemaVersion != job.native_planning["schemaVersion"] or preflight.templateFingerprint != job.template_input["packageFingerprint"] or preflight.outlineHash != fingerprint(job.plan) or len(preflight.pages) != len(outline.pages):
        raise AppError(409, "native_outline_changed", "大纲、模板与已校验教学安排不属于同一组输入")
    expected_sequence = ordered_native_sequence(bindings, scanned, len(outline.pages))
    if preflight.sequence != expected_sequence or [page.model_dump(mode="json") for page in preflight.sequence] != job.native_planning["sequence"]:
        raise AppError(409, "native_outline_changed", "已确认编排与固定的模板原顺序序列不一致")
    prototypes = execution_prototypes(bindings)
    checked_assets = set()
    for index, (planned, blueprint) in enumerate(zip(outline.pages, preflight.pages, strict=True)):
        validation = preflight.layoutValidation[index]
        if validation.blueprintHash != fingerprint(blueprint.model_dump(mode="json")) or validation.layoutPolicy != LAYOUT_POLICY or validation.render.get("status") != "validated" or validation.render.get("layoutPolicy") != LAYOUT_POLICY:
            raise AppError(409, "native_outline_changed", "已确认页面缺少对应的原生排版校验", pageIndex=index)
        if blueprint.pendingMedia and (validation.render.get("scope") != "text-and-template-geometry" or validation.render.get("mediaValidated") is not False):
            raise AppError(409, "native_outline_changed", "待生成素材不能被标记为已完成媒体渲染核对", pageIndex=index)
        prototype = prototypes.get(blueprint.layoutId)
        if prototype is None or prototype != blueprint.prototype or blueprint.templateFingerprint != preflight.templateFingerprint:
            raise AppError(409, "native_outline_changed", "已选模板页与固定模板不一致", pageIndex=index)
        if preflight.sequence[index].sourcePageNumber != prototype.pageNumber:
            raise AppError(409, "native_outline_changed", "固定模板页码与真实源页面不一致", pageIndex=index)
        expected = build_native_blueprint(planned, prototype, bindings, scanned, blueprint.materials, index, blueprint_text_formatting(blueprint), media_assets=blueprint.mediaAssets)
        if expected != blueprint:
            raise AppError(409, "native_outline_changed", "已确认大纲与原生区域编排不一致", pageIndex=index)
        for item in blueprint.materials:
            signature = (item.asset.id, item.asset.sha256)
            if signature in checked_assets:
                continue
            try:
                _read_asset(item.reference(), db, settings)
            except AppError as error:
                error.details.update(pageIndex=index, pageId=blueprint.pageId)
                raise
            checked_assets.add(signature)
        for item in blueprint.mediaAssets:
            for reference in (item.asset, item.sourceAsset, item.poster):
                if reference is not None and (reference.id, reference.sha256) not in checked_assets:
                    try:
                        media_bytes(reference, db, settings)
                    except AppError as error:
                        error.details.update(pageIndex=index, pageId=blueprint.pageId, slotId=item.slotId, objectId=item.objectId)
                        raise
                    checked_assets.add((reference.id, reference.sha256))
    if require_assets:
        require_materials_ready(preflight)
    return outline, preflight
