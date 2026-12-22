"""Strictly validate bindings, native targets, capacities and presentation requirements."""

from app.core.errors import AppError
from app.services.pptx.capacity import capacity


def source_limit(prototype, field):
    if field != "content":
        return 3 if field in {"answer", "image", "imageLabel"} else 1
    limits = (
        source.stop if source.stop is not None else source.start + slot.maxItems
        for slot in prototype.slots
        for source in slot.sources
        if source.field == field
    )
    return max(limits, default=0)


def validate_bindings(bindings, scanned):
    issues, capacities = [], {}
    def issue(code, message, prototype=None, slot=None):
        issues.append({"code": code, "message": message, "prototypeId": prototype.id if prototype else None, "slotId": slot.id if slot else None})
    if bindings.sourceSha256 != scanned["sourceSha256"]:
        issue("source_hash", "配置与 PPTX 指纹不一致")
    slides = {s["slideId"]: s for s in scanned["slides"]}
    enabled = [p for p in bindings.prototypes if p.enabled]
    if not enabled:
        issue("no_prototype", "自动识别未发现可用的教学原型")
    for prototype in enabled:
        slide = slides.get(prototype.slideId)
        if slide is None:
            issue("slide_missing", "原生幻灯片不存在", prototype)
            continue
        if prototype.pageNumber != slide["pageNumber"]:
            issue("page_number", "展示页码与原生幻灯片不一致", prototype)
        if not prototype.activities:
            issue("activities", "自动识别未确定页面教学用途", prototype)
        if slide["limitations"]:
            issue("unsupported_prototype", "；".join(slide["limitations"]), prototype)
        by_id = {obj["id"]: obj for obj in slide["objects"]}
        targets, covered_sources = set(), set()
        for rule in [*prototype.slots, *prototype.objects]:
            obj = by_id.get(rule.target.objectId)
            if obj is None or obj["sha256"] != rule.target.objectSha256:
                issue("target_changed", "自动绑定目标不存在或源文件发生变化", prototype, rule if hasattr(rule, "sources") else None)
                continue
            # Multiple writes to one object (including subranges) are deliberately rejected.
            if obj["id"] in targets:
                issue("duplicate_target", "同一对象只能配置一次，不能重叠写入", prototype)
            targets.add(obj["id"])
            if not hasattr(rule, "sources"):
                if rule.target.paragraph is not None or rule.target.cells is not None:
                    issue("cleanup_range", "清理规则只接受完整对象", prototype)
                if rule.action == "clear" and (obj["kind"] != "text" or not obj["dynamicSupported"]):
                    issue("cleanup_unsupported", "此对象不支持安全清空，可保留或先在源文件中处理", prototype)
                if rule.action == "clear" and any(a["scope"] != "object" for a in obj["animations"]):
                    issue("cleanup_animation", "段落或字符动画对象不能清空，请在原文件中处理", prototype)
                continue
            slot = rule
            for source in slot.sources:
                limit = source_limit(prototype, source.field)
                stop = source.stop if source.stop is not None else limit
                tokens = {(source.field, i) for i in range(source.start, stop)}
                if stop > limit or not tokens or covered_sources.intersection(tokens):
                    issue("source_distribution", "自动绑定的教学内容范围无效或重复", prototype, slot)
                covered_sources.update(tokens)
            image_fill = slot.operation == "fill-image" and slot.kind == "image" and obj.get("imageRegionSupported", False)
            if not obj["dynamicSupported"] or (not image_fill and slot.kind != obj["kind"]) or (slot.operation == "fill-image" and not image_fill):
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
                    if cap["lines"] < 1 or cap["unitsPerLine"] < 1:
                        issue("capacity", "原生区域没有可用文字容量", prototype, slot)
                    required_items = sum(source.field in {"heading", "task"} for source in slot.sources)
                    if slot.maxItems < required_items or slot.distribution == "paragraphs" and cap["lines"] < required_items:
                        issue("required_capacity", "原生区域无法同时容纳必须展示的标题或任务", prototype, slot)
                except AppError as error:
                    issue(error.code, error.message, prototype, slot)
                if slot.target.paragraph is not None and slot.target.paragraph >= len(obj["paragraphs"]):
                    issue("paragraph_missing", "目标段落不存在", prototype, slot)
                elif slot.target.run is not None and slot.target.run >= obj["runCounts"][slot.target.paragraph]:
                    issue("run_missing", "目标文字片段不存在", prototype, slot)
                selected_counts = obj["runCounts"][slot.target.paragraph:slot.target.paragraph+1] if slot.target.paragraph is not None else obj["runCounts"]
                selected_uniform = obj.get("uniformRuns", [False] * len(obj["runCounts"]))[slot.target.paragraph:slot.target.paragraph+1] if slot.target.paragraph is not None else obj.get("uniformRuns", [False] * len(obj["runCounts"]))
                if slot.target.run is None and any(count > 1 and not uniform for count, uniform in zip(selected_counts, selected_uniform, strict=True)):
                    issue("mixed_runs", "自动绑定无法安全保留不同文字片段的格式", prototype, slot)
                if slot.allowParagraphChange and any(a["scope"] != "object" for a in obj["animations"]):
                    issue("animation_range", "段落或字符动画不允许改变段落结构", prototype, slot)
                if any(a["scope"] == "characters" for a in obj["animations"]):
                    issue("character_animation", "带字符范围动画的动态文字暂不支持修改", prototype, slot)
            entrances = [a for a in obj["animations"] if a["presetClass"] == "entr"]
            if slot.presentation == "answer-reveal" and (not entrances or not any(a["click"] for a in entrances) or any(a["scope"] != "object" or a["interactive"] or a["presetClass"] not in {"entr"} for a in obj["animations"])):
                issue("answer_animation", "答案揭示需要真实的对象级点击入场，且不能混入退出、段落、字符或交互触发动画", prototype, slot)
            if slot.presentation == "initial" and entrances:
                issue("initial_animation", "自动呈现要求与原生入场不一致", prototype, slot)
            if slot.presentation == "native-entrance" and not entrances:
                issue("entrance_missing", "未找到原生入场动画，不能声明为原生入场", prototype, slot)
            if slot.labelSlotId and not any(s.id == slot.labelSlotId and any(src.field == "imageLabel" for src in s.sources) for s in prototype.slots):
                issue("label_binding", "图片标签须关联本原型的文字标签槽位", prototype, slot)
        for obj in slide["objects"]:
            if obj["kind"] in {"text", "table"} and obj["id"] not in targets:
                issue("unreviewed_text", f"自动绑定未处理文字：{obj['name']}", prototype)
            if obj["hidden"] and prototype.hiddenContent == "clear" and (obj["kind"] != "text" or not obj["dynamicSupported"] or obj["animations"]):
                issue("hidden_cleanup", f"隐藏对象无法安全清空，请在源文件处理或明确保留：{obj['name']}", prototype)
        first_steps = [animation.get("clickStep") for slot in prototype.slots if slot.presentation != "answer-reveal" and slot.target.objectId in by_id for animation in by_id[slot.target.objectId]["animations"] if animation["presetClass"] == "entr"]
        if any(step is None for step in first_steps) and any(slot.presentation == "answer-reveal" for slot in prototype.slots):
            issue("animation_order_unknown", "首次展示入场的主序列顺序无法确认，不能保证答案随后揭示", prototype)
        for slot in prototype.slots:
            if slot.presentation != "answer-reveal" or slot.target.objectId not in by_id:
                continue
            steps = [a.get("clickStep") for a in by_id[slot.target.objectId]["animations"] if a["presetClass"] == "entr"]
            if not steps or any(step is None for step in steps) or min(step for step in steps if step is not None) <= max((step for step in first_steps if step is not None), default=0):
                issue("answer_animation_order", "答案入场必须位于首次展示内容之后的独立点击步骤", prototype, slot)
        for required_field in ("heading", "task"):
            if (required_field, 0) not in covered_sources:
                issue("teaching_coverage", "启用原型必须配置页面标题及学生任务来源", prototype)
    return {"valid": not issues, "issues": issues, "capacities": capacities, "checks": {"source": "sha256", "targets": "slide-id-and-object-id", "visualAuthority": "template.pptx", "renderReview": "manual-required"}}
