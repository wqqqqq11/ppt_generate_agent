"""Plan semantic regions before drafting, then enforce the same teaching contract."""

from pydantic import ValidationError

from app.core.errors import AppError
from app.schemas.generation import (
    ClassroomDraftPage,
    ClassroomOutline,
    LearningActivity,
    PlannedPageContent,
)
from app.schemas.page_plan import BlueprintRegion, PageBlueprint
from app.schemas.template import ResolvedSlot, SlotBinding
from app.services.template_binding import fits_region, region_capacity


def needs_teaching_plan(value) -> bool:
    try:
        ClassroomOutline.model_validate(value)
    except ValidationError:
        return True
    return False


def _overlap(first, second):
    return (
        min(first.x + first.w, second.x + second.w) - max(first.x, second.x) > 0.1
        and min(first.y + first.h, second.y + second.h) - max(first.y, second.y) > 0.1
    )


def _visibility(binding, teaching):
    fields = {source.field for source in binding.sources}
    if "answer" in fields:
        return "answer"
    if "imageLabel" in fields:
        return "answer" if teaching.labelVisibility == "answer" else "always"
    if binding.questionWhenAnswers and teaching.answerReveal:
        return "question"
    return "always" if binding.visibility == "auto" else binding.visibility


def build_blueprints(outline, catalog, visual_groups):
    result = []
    for index, (page, prepared) in enumerate(zip(outline.pages, visual_groups, strict=True)):
        teaching = page.teaching
        if teaching is None:
            raise AppError(409, "outline_planning_required", "请先重新规划并确认逐页教学安排")
        texts = {
            "heading": [page.title], "task": [teaching.firstDisplay.prompt],
            "content": teaching.firstDisplay.content,
            "support": [teaching.firstDisplay.support] if teaching.firstDisplay.support else [],
            "answer": teaching.answerPlan,
            "imageLabel": [item.visual.label for item in prepared],
        }
        counts = {field: len(items) for field, items in texts.items()}
        counts.update(image=len(prepared), table=int(teaching.contentKind == "table"), formula=int(teaching.contentKind == "formula"))
        required = {(field, item) for field, count in counts.items() for item in range(count) if field not in texts or texts[field][item]}
        candidates, failures = [], []
        explicit_cover = page.activityType == "cover" and any("cover" in item["activities"] for item in catalog["bindings"].values())
        for layout_id, raw in catalog["bindings"].items():
            if explicit_cover and "cover" not in raw["activities"]:
                continue
            if raw["activities"] and page.activityType not in raw["activities"]:
                continue
            if not raw["minImages"] <= len(prepared) <= raw["maxImages"] or len(teaching.firstDisplay.content) < raw["minContentItems"]:
                continue
            covered: set[tuple[str, int]] = set()
            regions: dict[str, BlueprintRegion] = {}
            issues = []
            for slot_id, rules in raw["slots"].items():
                binding = SlotBinding.model_validate(rules)
                tokens = []
                for reference in binding.sources:
                    count = counts[reference.field]
                    stop = count if reference.stop is None else min(count, reference.stop)
                    tokens.extend((reference.field, i) for i in range(reference.start, stop) if (reference.field, i) in required)
                if not tokens:
                    if binding.required:
                        issues.append({"slotId": slot_id, "reason": "required_source_missing"})
                    continue
                if covered.intersection(tokens):
                    issues.append({"slotId": slot_id, "reason": "duplicate_content"})
                covered.update(tokens)
                if binding.kind != "text" and len(tokens) != 1:
                    issues.append({"slotId": slot_id, "reason": "object_count"})
                if "imageLabel" in {field for field, _ in tokens} and teaching.labelVisibility == "answer" and any(field != "imageLabel" for field, _ in tokens):
                    issues.append({"slotId": slot_id, "reason": "mixed_visibility_sources"})
                if len(tokens) > binding.maxItems:
                    issues.append({"slotId": slot_id, "reason": "item_capacity"})
                visual = ResolvedSlot.model_validate(catalog["layouts"][layout_id][slot_id])
                if binding.kind == "text" and not fits_region([texts[field][i] for field, i in tokens], visual.model_dump(exclude_none=True)):
                    issues.append({"slotId": slot_id, "reason": "planned_text_capacity"})
                visibility = _visibility(binding, teaching)
                if visibility == "answer" and any(field not in {"answer", "imageLabel"} for field, _ in tokens):
                    issues.append({"slotId": slot_id, "reason": "initial_content_hidden"})
                binding = binding.model_copy(update={"visibility": visibility})
                capacity = region_capacity(visual.model_dump(exclude_none=True))
                regions[slot_id] = BlueprintRegion(binding=binding, visual=visual, **capacity)
            if covered != required:
                issues.append({"reason": "unbound_content", "sources": [f"{field}[{i}]" for field, i in sorted(required - covered)]})
            active = list(regions.items())
            for i, (first_id, first) in enumerate(active):
                for second_id, second in active[i + 1:]:
                    if _overlap(first.visual.frame, second.visual.frame) and {first.binding.visibility, second.binding.visibility} != {"question", "answer"}:
                        issues.append({"reason": "simultaneous_overlap", "slots": [first_id, second_id]})
            if issues:
                failures.append({"layoutId": layout_id, "issues": issues})
                continue
            wasted = 0.0
            for region in regions.values():
                if region.binding.kind != "image":
                    continue
                reference = region.binding.sources[0]
                item = prepared[reference.start]
                if item.width and item.height:
                    frame = region.visual.frame
                    ratio = item.width / item.height / (frame.w / frame.h)
                    wasted += 1 - min(ratio, 1 / ratio)
            unused_answer = not teaching.answerReveal and any(source["field"] == "answer" for binding in raw["slots"].values() for source in binding["sources"])
            candidates.append((raw["priority"] - wasted * 100 - (30 if unused_answer else 0), layout_id, regions))
        if not candidates:
            raise AppError(422, "page_planning_failed", "当前模板无法完整容纳本页已确认的教学安排", pageIndex=index, pageId=f"p{index + 1}", candidates=failures)
        _, layout_id, regions = max(candidates, key=lambda item: (item[0], item[1]))
        blueprint = PageBlueprint(pageId=f"p{index + 1}", pageIndex=index, title=page.title, activityType=page.activityType, teaching=teaching, templateId=catalog["id"], templateFingerprint=catalog["fingerprint"], layoutId=layout_id, regions=regions, materials=prepared)
        from app.services.classroom import validate_task

        preview = ClassroomDraftPage(heading=page.title, activity=LearningActivity(kind=page.activityType, prompt=teaching.firstDisplay.prompt, content=teaching.firstDisplay.content, responseFrame=teaching.firstDisplay.support, answer=teaching.answerPlan, materials=[item.visual for item in prepared]))
        validate_task(preview, index, [item.visual for item in prepared], blueprint=blueprint)
        result.append(blueprint)
    return result


def writer_plan(blueprint):
    return {
        "pageId": blueprint.pageId, "title": blueprint.title,
        "activityType": blueprint.activityType,
        "teaching": blueprint.teaching.model_dump(mode="json", exclude={"materials"}),
        "layoutId": blueprint.layoutId,
        "regions": {
            key: {"kind": region.binding.kind, "sources": [item.model_dump(exclude_none=True) for item in region.binding.sources], "visibility": region.binding.visibility, "maxItems": region.binding.maxItems, "unitsPerLine": region.unitsPerLine, "lines": region.lines, "fontSizePt": region.visual.fontSizePt, "paragraphAfterPx": region.visual.paragraphAfterPx}
            for key, region in blueprint.regions.items()
        },
        "materials": [{"subject": item.visual.subject, "label": item.visual.label, "assetId": item.asset.id, "width": item.width, "height": item.height} for item in blueprint.materials],
    }


def assemble_page(content: PlannedPageContent, blueprint: PageBlueprint):
    teaching = blueprint.teaching
    def mismatch(message, field):
        raise AppError(422, "page_plan_mismatch", message, pageId=blueprint.pageId, pageIndex=blueprint.pageIndex, field=field)

    if content.pageId != blueprint.pageId:
        mismatch("正文页面标识必须遵守已确认编排", "pageId")
    if len(content.content) != len(teaching.firstDisplay.content):
        mismatch("正文必须逐条覆盖已规划的首次展示内容", "content")
    if len(content.answer) != len(teaching.answerPlan):
        mismatch("答案数量必须遵守编排；不揭示答案的页面不得生成 answer", "answer")
    actual_kind = "table" if content.columns else "formula" if content.formula else "text"
    if actual_kind != teaching.contentKind:
        mismatch("页面内容类型必须遵守编排", "contentKind")
    try:
        page = ClassroomDraftPage(
            heading=blueprint.title,
            activity=LearningActivity(kind=blueprint.activityType, prompt=teaching.firstDisplay.prompt, content=content.content, responseFrame=teaching.firstDisplay.support, answer=content.answer, materials=[item.visual.model_copy(deep=True) for item in blueprint.materials]),
            columns=content.columns, rows=content.rows, formula=content.formula, citations=content.citations,
        )
    except ValidationError as error:
        raise AppError(422, "draft_invalid", "页面内容未通过现有课堂规则", pageId=blueprint.pageId, pageIndex=blueprint.pageIndex, issues=error.errors(include_input=False, include_context=False, include_url=False)) from error
    from app.services.classroom import validate_task

    validate_task(page, blueprint.pageIndex, [item.visual for item in blueprint.materials], blueprint=blueprint)
    return page
