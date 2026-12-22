"""Compile semantic choices into verified native object bindings."""

from collections import defaultdict

from app.core.errors import AppError
from app.schemas.native_template import NativeBindings, NativePrototype, NativeSlot, NativeSource, NativeTarget, ObjectDisposition
from app.schemas.template_recognition import RecognizedPage
from app.services.pptx.capacity import capacity
from app.services.templates.constants import BODY_ACTIVITIES, SOURCE_LABELS


def native_target(obj, choice=None):
    return NativeTarget(objectId=obj["id"], objectSha256=obj["sha256"], paragraph=choice.paragraph if choice else None, run=choice.run if choice else None)


def compile_page(slide, recognition: RecognizedPage):
    observed = slide["objects"]
    by_id = {obj["id"]: obj for obj in observed}
    indexes = [choice.objectIndex for choice in recognition.objects]
    if len(indexes) != len(set(indexes)) or set(indexes) != set(range(len(observed))):
        raise AppError(422, "template_recognition_objects", "自动识别未完整对应真实页面对象，请重试", pageNumber=slide["pageNumber"])
    prototype = NativePrototype(id=f"prototype_{slide['slideId']}", name=recognition.name, slideId=slide["slideId"], pageNumber=slide["pageNumber"], enabled=recognition.role != "reference", activities=["cover"] if recognition.role == "cover" else ["summary"] if recognition.role == "summary" else list(BODY_ACTIVITIES) if recognition.role == "body" else [], notes="clear", hiddenContent="clear")
    if not prototype.enabled:
        return prototype
    choices = sorted(recognition.objects, key=lambda choice: choice.objectIndex)
    for index, choice in enumerate(choices):
        obj = observed[choice.objectIndex]
        if obj.get("imagePrompt"):
            if not obj.get("imageRegionSupported"):
                raise AppError(422, "template_image_region_unsupported", "插图提示区域含不支持的原生结构，不能只清空提示而省略图片", objectName=obj["name"])
            choices[index] = choice.model_copy(update={"usage": "dynamic", "sources": ["image"], "paragraph": None, "run": None})
    for field in ("heading", "task", "support"):
        duplicates = [choice for choice in choices if choice.usage == "dynamic" and field in choice.sources]
        if len(duplicates) > 1:
            conflicts = [{"objectIndex": choice.objectIndex, "name": observed[choice.objectIndex]["name"], "text": observed[choice.objectIndex]["text"][:300]} for choice in duplicates]
            raise AppError(422, "template_recognition_distribution", f"{SOURCE_LABELS[field]}（{field}）只有一个内容值，只能绑定一个对象；请区分固定标识与实际教学内容", field=field, maxBindings=1, conflicts=conflicts, resolution="保留真实内容框的用途，固定品牌/栏目文字保持 fixed；分栏正文改用 content 列表，不修改页面角色或虚构对象")
    for choice in choices:
        obj = observed[choice.objectIndex]
        if choice.usage != "dynamic":
            prototype.objects.append(ObjectDisposition(target=native_target(obj), action="keep" if choice.usage == "fixed" else "clear"))
            continue
        if not obj["dynamicSupported"] or obj["kind"] not in {"text", "image"}:
            raise AppError(422, "template_recognition_operation", "自动绑定选择了不能安全修改的对象", objectName=obj["name"])
        fields = choice.sources
        image_region = fields == ["image"] and obj["kind"] == "text" and obj.get("imageRegionSupported", False)
        if obj["kind"] == "image" and fields != ["image"] or obj["kind"] == "text" and "image" in fields and not image_region:
            raise AppError(422, "template_recognition_type", "自动识别的内容用途与真实对象类型不一致", objectName=obj["name"])
        if image_region and (choice.paragraph is not None or choice.run is not None):
            raise AppError(422, "template_recognition_type", "图片区域只接受完整原生对象", objectName=obj["name"])
        animations = obj["animations"]
        reveal = "answer" in fields
        entrance = any(a["presetClass"] == "entr" for a in animations)
        fixed_structure = choice.paragraph is not None or any(a["scope"] != "object" for a in animations)
        is_image = obj["kind"] == "image" or image_region
        slot = NativeSlot(id=f"slot_{obj['id']}", name=obj["name"][:160] or "教学内容", kind="image" if is_image else "text", purpose=" / ".join(SOURCE_LABELS[field] for field in fields), target=native_target(obj, choice), sources=[NativeSource(field=field) for field in fields], required=is_image or any(field in {"heading", "task"} for field in fields), minItems=1 if is_image else 0, maxItems=1 if is_image else 7, distribution="single" if is_image else "paragraphs", operation="fill-image" if image_region else "replace-image" if is_image else "replace-text", allowParagraphChange=not is_image and not fixed_structure, inheritParagraph=choice.paragraph or 0, presentation="answer-reveal" if reveal else "native-entrance" if entrance else "initial", freezeAutoFit=obj.get("freezeAutoFit", False) if not is_image else False)
        if choice.paragraph is not None:
            slot.distribution = "join"
            slot.separator = " " if choice.run is not None else "\n"
        prototype.slots.append(slot)
    # Two text regions (a title and a body) are sufficient for the ordinary
    # heading/task/content/support contract. No teacher has to split the body.
    body = [slot for slot in prototype.slots if slot.kind == "text" and not any(s.field in {"heading", "answer", "imageLabel"} for s in slot.sources)]
    existing = {source.field for slot in prototype.slots for source in slot.sources}
    if body:
        destination = max(body, key=lambda slot: by_id[slot.target.objectId]["frame"]["w"] * by_id[slot.target.objectId]["frame"]["h"])
        for field in ("task", "content", "support"):
            if field not in existing:
                destination.sources.append(NativeSource(field=field))
        destination.sources.sort(key=lambda source: {"task": 0, "content": 1, "support": 2}.get(source.field, 3))
        destination.required = any(source.field in {"heading", "task"} for source in destination.sources)
        destination.purpose = " / ".join(SOURCE_LABELS[s.field] for s in destination.sources)
    by_field = defaultdict(list)
    for slot in prototype.slots:
        for source in slot.sources:
            by_field[source.field].append((slot, source))
    for field, references in by_field.items():
        limit = 3 if field in {"answer", "image", "imageLabel"} else 1
        if field != "content" and len(references) > limit:
            raise AppError(422, "template_recognition_distribution", "自动绑定的来源数量超过该字段允许范围", field=field, maxBindings=limit, actualBindings=len(references))
        for index, (slot, source) in enumerate(references):
            source.start = index
            source.stop = index + 1 if index < len(references) - 1 or field in {"image", "imageLabel"} else None
    for slot in prototype.slots:
        obj = next(obj for obj in observed if obj["id"] == slot.target.objectId)
        # Every paragraph takes at least one line. Keep the existing per-region
        # resource bound, while allowing as many body regions as the template has.
        budget = min(20, max(1, capacity(obj, slot)["lines"])) if slot.kind == "text" and slot.distribution == "paragraphs" else 20
        item_limits = []
        for source in slot.sources:
            if source.stop is not None:
                item_limits.append(source.stop - source.start)
            elif source.field == "content":
                item_limits.append(budget)
            else:
                item_limits.append((3 if source.field == "answer" else 1) - source.start)
        slot.maxItems = min(budget, sum(item_limits))
        if slot.kind == "text" and not slot.allowParagraphChange and slot.target.paragraph is None:
            slot.maxItems = min(slot.maxItems, len(obj["paragraphs"]))
        if slot.maxItems < 1:
            raise AppError(422, "template_recognition_capacity", "识别出的文字区域没有可用段落")
        # Revalidate after deriving list ranges and structural constraints.
        NativeSlot.model_validate(slot.model_dump())
    for choice in choices:
        if choice.labelObjectIndex is None:
            continue
        image = next((s for s in prototype.slots if s.target.objectId == observed[choice.objectIndex]["id"] and s.kind == "image"), None)
        if choice.labelObjectIndex >= len(observed):
            raise AppError(422, "template_recognition_label", "图片标签不对应真实对象")
        label_slot = next((s for s in prototype.slots if s.target.objectId == observed[choice.labelObjectIndex]["id"] and any(r.field == "imageLabel" for r in s.sources)), None)
        if image is None or label_slot is None:
            raise AppError(422, "template_recognition_label", "图片和标签的自动关联无效")
        image.labelSlotId = label_slot.id
        label_slot.sources[0].start = image.sources[0].start
        label_slot.sources[0].stop = image.sources[0].stop
    first_steps = [a.get("clickStep") for slot in prototype.slots if not any(s.field in {"answer", "imageLabel"} for s in slot.sources) for a in by_id[slot.target.objectId]["animations"] if a["presetClass"] == "entr"]
    for slot in prototype.slots:
        if [source.field for source in slot.sources] != ["imageLabel"]:
            continue
        animations = by_id[slot.target.objectId]["animations"]
        steps = [a.get("clickStep") for a in animations if a["presetClass"] == "entr"]
        if animations and steps and not any(step is None for step in first_steps + steps) and all(a["scope"] == "object" and a["presetClass"] == "entr" and not a["interactive"] for a in animations) and any(a["click"] for a in animations) and min(steps) > max(first_steps, default=0):
            slot.presentation = "answer-reveal"
    return NativePrototype.model_validate(prototype.model_dump())


def compile_bindings(template_id, name, scanned, recognitions):
    if len(recognitions) != len(scanned["slides"]):
        raise AppError(422, "template_recognition_pages", "自动识别尚未完成全部源页面")
    pages = [compile_page(slide, RecognizedPage.model_validate(raw)) for slide, raw in zip(scanned["slides"], recognitions, strict=True)]
    active = [page for page in pages if page.enabled]
    bodies = [p for p in active if any(activity in BODY_ACTIVITIES for activity in p.activities)]
    if not bodies:
        raise AppError(422, "template_no_teaching_page", "这份 PPT 未识别出可安全复用的教学正文页，请重试或换一份 PPT")
    # Reuse a body for a bookend only when the source has no dedicated one.
    # An unavailable dedicated bookend must never be silently substituted.
    for activity in ("cover", "summary"):
        if not any(page.activities == [activity] for page in active):
            for page in bodies:
                page.activities.append(activity)
    return NativeBindings(templateId=template_id, name=name, sourceSha256=scanned["sourceSha256"], prototypes=pages)
