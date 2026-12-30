"""Derive model-facing page contracts without changing durable outline schemas."""

import math
from types import GenericAlias
from typing import Annotated, Literal, NoReturn, Union

from pydantic import ConfigDict, Field, StringConstraints, create_model, field_validator

from app.core.errors import AppError
from app.core.identifiers import fingerprint
from app.schemas.generation import (
    ACTIVITY_TASK_TYPES,
    DIRECT_DISPLAY_ACTIVITIES,
    DIRECT_DISPLAY_TASK_TYPES,
    GeneratedMediaPlan,
    InitialDisplayPlan,
    LearningVisual,
)
from app.schemas.native_planning import (
    GeneratedPageTeachingPlan,
    NativePageTeachingDraft,
    NativePageRegionRepair,
    NativeRegionRepair,
    NativeRegionValues,
)
from app.schemas.rich_text import NativeTextFormatting, NativeTextFragment


def _literal(values):
    return Literal.__getitem__(tuple(values))


def _union(types):
    return types[0] if len(types) == 1 else Union.__getitem__(tuple(types))


def _constant(value):
    return _literal((value,)), Field(default=value)


def _array(item, minimum=0, maximum=200):
    field = Field(min_length=minimum, max_length=maximum) if minimum else Field(default_factory=list, min_length=0, max_length=maximum)
    annotation = GenericAlias(list, type(None) if maximum == 0 else item)
    return annotation, field


def _model(name, base, fields, *, supplied=(), validators=None, description=None):
    supplied = frozenset(supplied)

    def schema_extra(schema):
        # Fields remain validated if returned, but the model need not copy them.
        for key in supplied:
            schema.get("properties", {}).pop(key, None)
        if "required" in schema:
            schema["required"] = [key for key in schema["required"] if key not in supplied]

    parent = type(f"{name}Base", (base,), {
        "__module__": __name__,
        "model_config": ConfigDict(json_schema_extra=schema_extra, validate_default=True),
    })
    return create_model(
        name, __base__=parent, __validators__=validators or {},
        __doc__=description, **fields,
    )


def _required(region):
    return bool(region["required"] or region.get("minItems", 0) or region.get("empty") == "reject")


def _conflict(plan, message, **details) -> NoReturn:
    raise AppError(422, "native_page_contract_conflict", message, pageId=plan["pageId"], **details)


def _source_capacity(region, source, limits):
    start, field = source["start"], source["field"]
    count = min(region["maxItems"], source.get("stop", start + region["maxItems"]) - start)
    if field in {"heading", "task", "support"}:
        count = min(1, count)
    if region["distribution"] == "single":
        count = min(1, count)
    if region["kind"] == "text" and not region["allowParagraphChange"] and region["distribution"] != "join":
        count = min(count, region["paragraphCount"])
    return min(count, limits.get(field, {}).get("maxItems", count))


def page_rules(plan, *, media_planning):
    """Use only exact structural bounds; geometric estimates remain render-checked."""
    brief, regions = plan["brief"], plan["contract"]["regions"]
    activity = brief["activityType"]
    allowed = ACTIVITY_TASK_TYPES.get(activity)
    if not allowed:
        _conflict(plan, "本页活动没有对应的合法教学任务类型", activityType=activity)
    bounds = {field: [0, 0] for field in ("heading", "task", "content", "support", "answer", "image", "imageLabel")}
    label_modes, reveal_regions = set(), []
    for region_id, region in regions.items():
        sources = region["sources"]
        limits = {item["field"]: item for item in region.get("sourceLimits", [])}
        capacities = [_source_capacity(region, source, limits) for source in sources]
        needed = max(region.get("minItems", 0), int(_required(region)))
        if region["kind"] == "text" and not region["allowParagraphChange"]:
            paragraphs = region["paragraphCount"]
            if region["distribution"] == "join":
                if needed and paragraphs != 1:
                    _conflict(plan, "合并文字区域与固定段落数量冲突", slotId=region_id)
            elif needed:
                needed = max(needed, paragraphs)
        available = min(region["maxItems"], sum(capacities), 1 if region["distribution"] == "single" else region["maxItems"])
        if needed > available:
            _conflict(plan, "区域的必填条数超过来源的合计容量", slotId=region_id, minimum=needed, maximum=available)
        for source_index, source in enumerate(sources):
            field, start = source["field"], source["start"]
            if field not in bounds:
                continue
            count = capacities[source_index]
            minimum = max(limits.get(field, {}).get("reservedItems") or 0, needed - (sum(capacities) - count))
            if minimum > count:
                _conflict(plan, "区域的必填条数超过本页实际来源容量", slotId=region_id, field=field, minimum=minimum, maximum=count)
            bounds[field][0] = max(bounds[field][0], start + minimum if minimum else 0)
            bounds[field][1] = max(bounds[field][1], start + count)
            if field == "imageLabel":
                label_modes.add("answer" if region["presentation"] == "answer-reveal" else "initial")
            if field in {"answer", "imageLabel"} and region["presentation"] == "answer-reveal":
                reveal_regions.append(region)

    can_reveal = bool(reveal_regions) and activity not in DIRECT_DISPLAY_ACTIVITIES and any(task not in DIRECT_DISPLAY_TASK_TYPES for task in allowed)
    must_reveal = any(_required(region) for region in reveal_regions)
    if must_reveal and not can_reveal:
        _conflict(plan, "本页活动禁止答案揭示，但模板含必填揭示区域", activityType=activity)
    if must_reveal:
        allowed = tuple(task for task in allowed if task not in DIRECT_DISPLAY_TASK_TYPES)
    if not can_reveal:
        bounds["answer"] = [0, 0]
    label_required_answer = any(_required(region) and any(source["field"] == "imageLabel" for source in region["sources"]) for region in reveal_regions)
    if label_required_answer and any(_required(region) and region["presentation"] != "answer-reveal" and any(source["field"] == "imageLabel" for source in region["sources"]) for region in regions.values()):
        _conflict(plan, "同页必填图片标签同时要求首次展示与答案揭示")
    intents = brief.get("mediaUses", []) if media_planning else []
    if media_planning:
        indices = sorted(item["sourceIndex"] for item in intents if item["kind"] == "image")
        if indices != list(range(len(indices))):
            _conflict(plan, "本页已规划图片的来源索引须连续，不能用空图片填补索引", imageIndices=indices)
        count = len(indices)
        if not bounds["image"][0] <= count <= bounds["image"][1]:
            _conflict(plan, "全课图片规划与本页必填来源条数不一致", imageCount=count, bounds=bounds["image"])
        bounds["image"] = [count, count]
    for field, bound in bounds.items():
        maximum = 1 if field in {"heading", "task", "support"} else 20 if field in {"image", "imageLabel"} else 200
        bound[1] = min(bound[1], maximum)
        if bound[0] > bound[1]:
            _conflict(plan, "本页来源条数超出字段协议上限", field=field, minimum=bound[0], maximum=bound[1])
    return {
        "activityType": activity, "taskTypes": allowed, "bounds": bounds,
        "canReveal": can_reveal, "mustReveal": must_reveal,
        "labelModes": label_modes, "labelRequiredAnswer": label_required_answer,
        "intents": intents,
    }


def _visual_model(name, rules, context):
    sources = context.get("materialSources", {})
    image_ids = tuple(item["imageBlockId"] for item in sources.get("uploadedImages", []))
    fields = {"assetKey": _constant(None)}
    supplied = {"assetKey"}
    if image_ids:
        fields["imageBlockId"] = (_literal((*image_ids, None)), Field(default=None))
    else:
        fields["imageBlockId"] = _constant(None)
        supplied.add("imageBlockId")
    if not rules["bounds"]["imageLabel"][1]:
        fields["label"] = _constant("")
        supplied.add("label")
    return _model(name, LearningVisual, fields, supplied=supplied)


def _media_model(name, intent, region):
    fields = {key: _constant(intent[key]) for key in ("kind", "slotId", "objectId", "sourceIndex", "purpose")}
    fields["slotId"] = (_literal((intent["slotId"],)), ...)
    supplied = {"kind", "objectId", "sourceIndex", "purpose"}
    kind = intent["kind"]
    if kind == "image":
        fixed = {"targetDurationSeconds": None, "audioMode": None, "lyrics": "", "soundscape": "", "music": ""}
    else:
        window = region["targetDurationSeconds"]
        minimum, maximum = math.ceil(window["min"]), math.floor(window["max"])
        if minimum > maximum:
            raise AppError(422, "native_media_plan", "模板播放窗口没有合法的整数目标时长", slotId=intent["slotId"], durationWindow=window)
        fields["targetDurationSeconds"] = (int, Field(ge=minimum, le=maximum))
        fixed = {"audioMode": None, "lyrics": "", "music": "N/A"} if kind == "video" else {"composition": "", "soundscape": "", "music": ""}
        if kind == "audio":
            fields["audioMode"] = (Literal["speech", "dialogue"], Field(description="根据本页任务选择自然朗读或角色对白，不生成纯音乐、歌曲或吟诵。"))
            fields["lyrics"] = (str, Field(min_length=1, max_length=3000, description="仅填写这段音频实际要说的原文。朗读为本页所需的示范原文，对白为带角色标记的逐句台词；不把整页、课堂流程或表演指令机械读出，不额外添加 chant 或串场口令。"))
            fields["style"] = (str, Field(min_length=1, max_length=500, description="站在当前页教学示范角度，简洁指定语言、适龄声线和自然语速。仅用正常说话和自然短停顿，不混入音乐、演唱、固定节拍、拍手、吟诵或配器，不用逐字拖音体现慢速。"))
            fields["targetDurationSeconds"] = (int, Field(ge=minimum, le=maximum, description="根据实际脚本及自然停顿估计播放时长；不把整页教学、讨论或学生跟读时间当作音频长度，不靠拖音、长空白或重复凑时长。"))
    for key, value in fixed.items():
        fields[key] = _constant(value)
        supplied.add(key)
    return _model(name, GeneratedMediaPlan, fields, supplied=supplied)


def _formatting_model(name, region_id, region):
    structure = region["textStructure"]
    counts = structure["runCounts"]
    all_runs = sorted({index for count in counts for index in range(count)})
    fragment = _model(f"{name}Fragment", NativeTextFragment, {"run": (_literal(all_runs or (0,)), ...)})
    fragments = Annotated.__class_getitem__((GenericAlias(list, fragment), Field(min_length=1, max_length=1000)))
    paragraph = _union((fragments, type(None)))
    exact = not region["allowParagraphChange"]

    def check_runs(cls, paragraphs):
        for index, fragments in enumerate(paragraphs):
            source_index = structure["targetParagraph"]
            if source_index is None:
                source_index = index if len(paragraphs) == len(counts) else structure["inheritParagraph"]
            if source_index >= len(counts):
                raise ValueError(f"第 {index} 段没有对应的原生段落")
            for item in fragments or []:
                if item.run >= counts[source_index]:
                    raise ValueError(f"第 {index} 段只能引用原生 run 索引 0..{counts[source_index] - 1}；无原生片段时使用 null")
        return paragraphs

    return _model(name, NativeTextFormatting, {
        "slotId": (_literal((region_id,)), ...),
        "paragraphs": (GenericAlias(list, paragraph), Field(
            min_length=region["paragraphCount"] if exact else 0,
            max_length=region["paragraphCount"] if exact else min(20, region["maxItems"]),
            description="按实际填入段落排列；仅引用本段原生 run，拼接须逐字等于正文。统一格式或原文未变的段落可为 null。",
        )),
    }, validators={"check_runs": field_validator("paragraphs")(check_runs)})


def page_output_contract(plan, context):
    """Specialize the schema sent to the model; fixed values are injected as defaults."""
    media_planning = context.get("mediaPlanning", False)
    rules = page_rules(plan, media_planning=media_planning)
    brief, regions = plan["brief"], plan["contract"]["regions"]
    name = f"Page_{fingerprint(plan)[:12]}"
    display_fields, display_supplied = {}, set()
    for field, key in (("task", "prompt"), ("support", "support")):
        minimum, maximum = rules["bounds"][field]
        if not maximum:
            display_fields[key] = _constant("")
            display_supplied.add(key)
        elif minimum:
            display_fields[key] = (Annotated[str, StringConstraints(strip_whitespace=key == "prompt", min_length=1, max_length=100)], ...)
    text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    display_fields["content"] = _array(text, *rules["bounds"]["content"])
    if not rules["bounds"]["content"][1]:
        display_supplied.add("content")
    display = _model(f"{name}Display", InitialDisplayPlan, display_fields, supplied=display_supplied)
    visual = _visual_model(f"{name}Visual", rules, context)
    fields = {
        "mainTask": _constant(brief["mainTask"]), "contentKind": _constant("text"),
        "taskType": (_literal(rules["taskTypes"]), Field(default=rules["taskTypes"][0]) if len(rules["taskTypes"]) == 1 else ...),
        "firstDisplay": (display, ...),
        "answerPlan": _array(text, *rules["bounds"]["answer"]),
        "materials": _array(visual, *rules["bounds"]["image"]),
    }
    supplied = {"mainTask", "contentKind"}
    if len(rules["taskTypes"]) == 1:
        supplied.add("taskType")
    if not rules["canReveal"] or rules["mustReveal"]:
        fields["answerReveal"] = _constant(rules["mustReveal"])
        supplied.add("answerReveal")
    if rules["labelRequiredAnswer"]:
        fields["labelVisibility"] = _constant("answer")
        supplied.add("labelVisibility")
    elif not rules["canReveal"] or "answer" not in rules["labelModes"]:
        fields["labelVisibility"] = _constant("initial")
        supplied.add("labelVisibility")
    for field, source in (("answerPlan", "answer"), ("materials", "image")):
        if not rules["bounds"][source][1]:
            supplied.add(field)
    media = [_media_model(f"{name}Media{index}", intent, regions[intent["slotId"]]) for index, intent in enumerate(rules["intents"])]
    fields["media"] = _array(_union(media) if media else GeneratedMediaPlan, len(media), len(media))
    if not media:
        supplied.add("media")
    teaching = _model(f"{name}Teaching", GeneratedPageTeachingPlan, fields, supplied=supplied)
    formatting = [_formatting_model(f"{name}Format{index}", region_id, region) for index, (region_id, region) in enumerate(regions.items()) if region.get("richText") and region["kind"] == "text"]
    root_fields = {
        "pageId": _constant(plan["pageId"]), "teaching": (teaching, ...),
        "textFormatting": _array(_union(formatting) if formatting else NativeTextFormatting, 0, len(formatting)),
    }
    return _model(name, NativePageTeachingDraft, root_fields,
        supplied={"pageId", *({"textFormatting"} if not formatting else set())},
        description="只填写本 Schema 列出的字段。pageId、mainTask、唯一合法 taskType 和固定绑定由程序补齐；保留 brief 的全部知识点，不缩字号、不截断正文。区域容量为合计预算，最终仍需原生渲染校验。",
    )


def region_output_contract(plan, context, previous, region_id, *, identify_region=False):
    """Constrain a patch to its actual sources and preserve sibling array indices."""
    rules = page_rules(plan, media_planning=context.get("mediaPlanning", False))
    region = plan["contract"]["regions"][region_id]
    name = f"Region_{fingerprint({'plan': plan, 'regionId': region_id, 'identifyRegion': identify_region})[:12]}"
    visual = _visual_model(f"{name}Visual", rules, context)
    teaching = previous.teaching
    values = {"content": teaching.firstDisplay.content, "answer": teaching.answerPlan, "image": teaching.materials, "imageLabel": [item.label for item in teaching.materials]}
    variants = []
    for number, source in enumerate(region["sources"]):
        field, start = source["field"], source["start"]
        maximum = min(region["maxItems"], source.get("stop", start + region["maxItems"]) - start)
        minimum = 0
        if field in {"heading", "task", "support"}:
            minimum, maximum = (0 if field == "support" else 1), 1
        elif field in values:
            stop = min(source.get("stop", len(values[field])), len(values[field]))
            later = any(other_id != region_id and any(item["field"] == field and item.get("stop", 201) > stop for item in other["sources"]) for other_id, other in plan["contract"]["regions"].items())
            if later:
                minimum = maximum = max(0, stop - start)
        fields = {"field": (_literal((field,)), ...)}
        supplied = set()
        if field in {"image", "audio", "video"}:
            intent = next((item for item in rules["intents"] if item["slotId"] == region_id), None)
            if intent is None:
                intent = next((item.model_dump(mode="json") for item in teaching.media if item.slotId == region_id), None)
            media = _media_model(f"{name}Media{number}", intent, region) if intent else None
            fields["texts"] = _array(str, 0, 0)
            fields["images"] = _array(visual, 0, maximum if field == "image" else 0)
            fields["media"] = _array(media or GeneratedMediaPlan, 0, 1 if media else 0)
            supplied.add("texts")
            if field != "image":
                supplied.add("images")
            if media is None:
                supplied.add("media")
        else:
            length = 48 if field == "heading" else 36 if field == "imageLabel" else 100
            text = Annotated[str, StringConstraints(max_length=length)]
            fields.update(texts=_array(text, minimum, maximum), images=_array(LearningVisual, 0, 0), media=_array(GeneratedMediaPlan, 0, 0))
            supplied.update(("images", "media"))
        variants.append(_model(f"{name}Change{number}", NativeRegionValues, fields, supplied=supplied))
    formatting = _formatting_model(f"{name}Format", region_id, region) if region.get("richText") else None
    fields = {
        "pageId": _constant(plan["pageId"]), "regionId": (_literal((region_id,)), ...) if identify_region else _constant(region_id),
        "changes": _array(_union(variants), 0, len(variants)),
        "textFormatting": (_union((formatting, type(None))), Field(default=None)) if formatting else _constant(None),
    }
    return _model(name, NativeRegionRepair, fields,
        supplied={"pageId", *({"regionId"} if not identify_region else set()), *({"textFormatting"} if formatting is None else set())},
        description="只修改指定区域的来源切片；texts 是该区域的新内容，不是整页数组。未返回的来源保持原样，不能移动其他区域的索引。",
    )


def page_region_output_contract(plan, context, previous, region_ids):
    """Expose only the permitted region variants in a single page repair call."""
    variants = [region_output_contract(plan, context, previous, region_id, identify_region=True) for region_id in region_ids]
    name = f"PageRepair_{fingerprint({'plan': plan, 'regionIds': region_ids})[:12]}"
    return _model(name, NativePageRegionRepair, {
        "pageId": _constant(plan["pageId"]),
        "patches": _array(_union(variants), 1, len(variants)),
    }, supplied={"pageId"}, description="一次处理当前页的全部已知几何问题。patches 每项必须以 regionId 选择允许的区域；每区至多一项，内容数组为该区域的来源切片，其他区域保持不变。")
