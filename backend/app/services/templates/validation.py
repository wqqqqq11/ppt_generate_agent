"""Strictly validate bindings, native targets, capacities and presentation requirements."""

from app.core.errors import AppError
from app.schemas.native_template import NativeMediaObject
from app.services.pptx.capacity import capacity
from app.services.templates.bindings import native_example
from app.services.templates.naming import validate_named_slide


def source_limit(prototype, field):
    if field in {"heading", "task", "support"}:
        return 1
    limits = (
        source.stop if source.stop is not None else source.start + slot.maxItems
        for slot in prototype.slots
        for source in slot.sources
        if source.field == field
    )
    return max(limits, default=0)


def validate_bindings(bindings, scanned):
    issues, capacities = [], {}
    def issue(code, message, prototype=None, slot=None, object_fact=None, **details):
        issues.append({"code": code, "message": message, "prototypeId": prototype.id if prototype else None, "pageNumber": prototype.pageNumber if prototype else None, "slideId": prototype.slideId if prototype else None, "slotId": slot.id if slot else None, "objectId": slot.target.objectId if slot else (object_fact or {}).get("id"), "objectName": slot.name if slot else (object_fact or {}).get("name"), **details})
    if bindings.sourceSha256 != scanned["sourceSha256"]:
        issue("source_hash", "配置与 PPTX 指纹不一致")
    slides = {s["slideId"]: s for s in scanned["slides"]}
    for prototype in bindings.prototypes:
        slide = slides.get(prototype.slideId)
        if slide is None:
            issue("slide_missing", "原生幻灯片不存在", prototype)
            continue
        if prototype.pageNumber != slide["pageNumber"]:
            issue("page_number", "展示页码与原生幻灯片不一致", prototype)
        try:
            declarations = validate_named_slide(slide)
        except AppError as error:
            issue(error.code, error.message, prototype, object_fact={"id": error.details.get("objectId"), "name": error.details.get("objectName")})
            continue
        if prototype.transition != slide.get("transition", {}):
            issue("transition_changed", "页面切换信息与原生页面不一致", prototype)
        if not prototype.activities:
            issue("activities", "自动识别未确定页面教学用途", prototype)
        if slide["limitations"]:
            issue("unsupported_prototype", "；".join(slide["limitations"]), prototype)
        by_id = {obj["id"]: obj for obj in slide["objects"]}
        targets, covered_sources = set(), set()
        for rule in [*prototype.slots, *prototype.objects]:
            obj = by_id.get(rule.target.objectId)
            if obj is None or obj["sha256"] != rule.target.objectSha256:
                issue("target_changed", "自动绑定目标不存在或源文件发生变化", prototype, rule if hasattr(rule, "sources") else None, object_fact={"id": rule.target.objectId, "name": rule.name})
                continue
            # Multiple writes to one object (including subranges) are deliberately rejected.
            if obj["id"] in targets:
                issue("duplicate_target", "同一对象只能配置一次，不能重叠写入", prototype, object_fact=obj)
            targets.add(obj["id"])
            declaration = declarations[obj["id"]]
            dynamic = hasattr(rule, "sources")
            if dynamic == (declaration["kind"] == "fixed"):
                issue("named_boundary", "绑定不能改变对象名称声明的固定或替换边界", prototype, rule if dynamic else None, object_fact=obj)
            if rule.name != obj["name"] or rule.semanticHint != declaration["hint"] or rule.example != native_example(obj) or rule.animations != obj["animations"]:
                issue("object_metadata", "对象名称、示例内容或动画记录与 PPTX 不一致", prototype, rule if dynamic else None, object_fact=obj)
            expected_media = NativeMediaObject.model_validate(obj["mediaInfo"]) if obj.get("mediaInfo") else None
            if rule.media != expected_media:
                issue("media_metadata", "媒体资源、对象区域、封面或播放关联与 PPTX 不一致", prototype, rule if dynamic else None, object_fact=obj)
            if not hasattr(rule, "sources"):
                if rule.action != "keep":
                    issue("fixed_action", "命名固定对象必须原样保留", prototype, object_fact=obj)
                if rule.target.paragraph is not None or rule.target.cells is not None:
                    issue("cleanup_range", "清理规则只接受完整对象", prototype, object_fact=obj)
                if rule.action == "clear" and (obj["kind"] != "text" or not obj["dynamicSupported"]):
                    issue("cleanup_unsupported", "此对象不支持安全清空，可保留或先在源文件中处理", prototype, object_fact=obj)
                if rule.action == "clear" and any(a["scope"] != "object" for a in obj["animations"]):
                    issue("cleanup_animation", "段落或字符动画对象不能清空，请在原文件中处理", prototype, object_fact=obj)
                continue
            slot = rule
            if slot.kind != declaration["kind"] or slot.target.paragraph is not None or slot.target.run is not None:
                issue("named_operation", "命名区域只允许对应类型的整对象替换", prototype, slot)
            if slot.kind == "image" and obj["frame"] and obj["frame"]["h"] > 0 and slot.imageAspectRatio != obj["frame"]["w"] / obj["frame"]["h"]:
                issue("image_aspect", "图片区域宽高比与原生区域不一致", prototype, slot)
            for source in slot.sources:
                limit = source_limit(prototype, source.field)
                stop = source.stop if source.stop is not None else limit
                tokens = {(source.field, i) for i in range(source.start, stop)}
                if stop > limit or not tokens or covered_sources.intersection(tokens):
                    issue("source_distribution", "自动绑定的教学内容范围无效或重复", prototype, slot)
                covered_sources.update(tokens)
            image_fill = slot.operation == "fill-image" and slot.kind == "image" and obj.get("imageRegionSupported", False)
            supported = obj.get("mediaReplacementSupported", False) if slot.kind in {"audio", "video"} else obj["dynamicSupported"]
            if not supported or (not image_fill and slot.kind != obj["kind"]) or (slot.operation == "fill-image" and not image_fill):
                issue("unsupported_operation", "该原生对象不支持所选动态填充操作", prototype, slot)
                continue
            if obj["hidden"]:
                issue("hidden_dynamic", "动态区域不能绑定隐藏对象", prototype, slot)
            if not image_fill and slot.freezeAutoFit != obj.get("freezeAutoFit", False):
                issue("autofit_policy", "自动填充策略与原生文字区域的自适应设置不一致", prototype, slot)
            if slot.target.cells is not None:
                issue("cells_unsupported", "本执行器尚未支持动态表格单元格范围", prototype, slot)
            if slot.kind == "text":
                try:
                    cap = capacity(obj, slot)
                    capacities[f"{prototype.id}/{slot.id}"] = cap
                    if slot.textCapacity != cap:
                        issue("capacity_metadata", "绑定中的文字容量与原生区域不一致", prototype, slot)
                    if cap["lines"] < 1 or cap["unitsPerLine"] < 1:
                        issue("capacity", "原生区域没有可用文字容量", prototype, slot)
                    required_items = sum(source.field in {"heading", "task"} for source in slot.sources)
                    if slot.maxItems < required_items or slot.distribution == "paragraphs" and cap["lines"] < required_items:
                        issue("required_capacity", "原生区域无法同时容纳必须展示的标题或任务", prototype, slot, requiredItems=required_items, maxItems=slot.maxItems)
                    if not slot.allowParagraphChange and slot.target.paragraph is None and slot.maxItems < len(obj["paragraphs"]):
                        issue("paragraph_capacity", "绑定条数不足以保持原生段落结构，请拆分文本框或重新分配来源", prototype, slot, requiredItems=len(obj["paragraphs"]), maxItems=slot.maxItems, sources=[source.field for source in slot.sources])
                except AppError as error:
                    issue(error.code, error.message, prototype, slot)
                if slot.target.paragraph is not None and slot.target.paragraph >= len(obj["paragraphs"]):
                    issue("paragraph_missing", "目标段落不存在", prototype, slot)
                elif slot.target.run is not None and slot.target.run >= obj["runCounts"][slot.target.paragraph]:
                    issue("run_missing", "目标文字片段不存在", prototype, slot)
                if obj.get("richText") and slot.allowParagraphChange:
                    issue("rich_text_paragraphs", "混合格式区域须保留原生段落结构", prototype, slot)
                if slot.allowParagraphChange and any(a["scope"] != "object" for a in obj["animations"]):
                    issue("animation_range", "段落或字符动画不允许改变段落结构", prototype, slot)
                if any(a["scope"] == "characters" for a in obj["animations"]):
                    issue("character_animation", "带字符范围动画的动态文字暂不支持修改", prototype, slot)
            entrances = [a for a in obj["animations"] if a["presetClass"] == "entr"]
            if slot.presentation == "answer-reveal" and (not entrances or any(a["scope"] != "object" or a["interactive"] or a["presetClass"] not in {"entr"} for a in obj["animations"])):
                issue("answer_animation", "答案揭示需要真实的对象级入场，且不能混入退出、段落、字符或交互触发动画", prototype, slot)
            if slot.presentation == "initial" and entrances:
                issue("initial_animation", "自动呈现要求与原生入场不一致", prototype, slot)
            if slot.presentation == "native-entrance" and not entrances:
                issue("entrance_missing", "未找到原生入场动画，不能声明为原生入场", prototype, slot)
            if slot.labelSlotId:
                label = next((s for s in prototype.slots if s.id == slot.labelSlotId), None)
                if label is None or [src.field for src in label.sources] != ["imageLabel"] or (label.sources[0].start, label.sources[0].stop) != (slot.sources[0].start, slot.sources[0].stop):
                    issue("label_binding", "图片说明须与本原型图片的来源范围一致", prototype, slot)
        for obj in slide["objects"]:
            if obj["id"] not in targets:
                issue("unreviewed_object", "绑定未完整处理对象", prototype, object_fact=obj)
            if obj["hidden"] and prototype.hiddenContent == "clear" and (obj["kind"] != "text" or not obj["dynamicSupported"] or obj["animations"]):
                issue("hidden_cleanup", "隐藏对象无法安全清空，请在源文件处理或明确保留", prototype, object_fact=obj)
        first_entrances = [{"objectId": slot.target.objectId, "objectName": slot.name, "entranceSteps": [animation.get("clickStep") for animation in by_id[slot.target.objectId]["animations"] if animation["presetClass"] == "entr"]} for slot in prototype.slots if slot.presentation != "answer-reveal" and slot.target.objectId in by_id]
        first_steps = [step for record in first_entrances for step in record["entranceSteps"]]
        if any(step is None for step in first_steps) and any(slot.presentation == "answer-reveal" for slot in prototype.slots):
            issue("animation_order_unknown", "首次展示入场的主序列顺序无法确认，不能保证答案随后揭示", prototype, blockingObjects=[record for record in first_entrances if None in record["entranceSteps"]])
        for slot in prototype.slots:
            if slot.presentation != "answer-reveal" or slot.target.objectId not in by_id:
                continue
            steps = [a.get("clickStep") for a in by_id[slot.target.objectId]["animations"] if a["presetClass"] == "entr"]
            if not steps or any(step is None for step in steps) or min(step for step in steps if step is not None) <= max((step for step in first_steps if step is not None), default=0):
                earliest = min((step for step in steps if step is not None), default=0)
                blockers = [record for record in first_entrances if any(step is None or step >= earliest for step in record["entranceSteps"])]
                issue("answer_animation_order", "答案入场必须位于首次展示内容之后；同一步骤可揭示多个答案", prototype, slot, answerSteps=steps, blockingObjects=blockers)
        labels = [slot.labelSlotId for slot in prototype.slots if slot.labelSlotId]
        if len(labels) != len(set(labels)):
            issue("label_duplicate", "同一图片说明不能关联多张图片", prototype)
        for slot in prototype.slots:
            if any(source.field == "imageLabel" for source in slot.sources) and slot.id not in labels:
                issue("label_unlinked", "图片说明须关联本页真实图片，普通说明文字可分配为 content", prototype, slot)
        expected_activities = {"cover"} if prototype.role == "cover" else {"summary"} if prototype.role == "ending" else None
        if expected_activities is not None and set(prototype.activities) != expected_activities:
            issue("role_activities", "页面用途与活动范围不一致", prototype)
    return {"valid": not issues, "issues": issues, "capacities": capacities, "checks": {"source": "sha256", "targets": "slide-id-and-object-id", "visualAuthority": "template.pptx", "renderReview": "manual-required"}}
