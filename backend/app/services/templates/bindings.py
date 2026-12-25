"""Compile model semantics inside author-declared native replacement boundaries."""

from collections import defaultdict
from copy import deepcopy

from pydantic import ValidationError

from app.core.errors import AppError
from app.schemas.native_template import NativeBindings, NativeExample, NativePrototype, NativeSlot, NativeSource, NativeTarget, ObjectDisposition
from app.schemas.template_recognition import RecognizedPage
from app.services.pptx.capacity import capacity
from app.services.templates.constants import BODY_ACTIVITIES, SOURCE_LABELS, page_role
from app.services.templates.constraints import text_policy
from app.services.templates.naming import validate_named_slide


def native_target(obj, choice=None):
    return NativeTarget(objectId=obj["id"], objectSha256=obj["sha256"], paragraph=choice.paragraph if choice else None, run=choice.run if choice else None)


def native_example(obj):
    return NativeExample(text=obj["text"], paragraphs=obj["paragraphs"], description=obj.get("description", ""), images=obj.get("exampleImages", []))


def bindings_for_prototypes(template_id, name, source_sha, prototypes):
    return NativeBindings(
        templateId=template_id, name=name, sourceSha256=source_sha, prototypes=prototypes,
    )


def _native_slot(obj, **values):
    try:
        return NativeSlot(**values)
    except ValidationError as error:
        raise AppError(422, "template_recognition_slot", "对象的语义来源组合不符合绑定约束", objectId=obj["id"], objectName=obj["name"], validationErrors=error.errors(include_input=False, include_context=False, include_url=False)) from error


def compile_page(slide, recognition: RecognizedPage, *, role):
    observed = slide["objects"]
    declarations = validate_named_slide(slide)
    if not recognition.inheritedContentSafe:
        raise AppError(422, "template_inherited_content", "母版或版式含无法替换的具体内容，请在源 PPTX 中整理后重新上传", pageNumber=slide["pageNumber"], reason=recognition.reason)
    by_id = {obj["id"]: obj for obj in observed}
    indexes = [choice.objectIndex for choice in recognition.objects]
    if len(indexes) != len(set(indexes)) or set(indexes) != set(range(len(observed))):
        raise AppError(422, "template_recognition_objects", "识别结果须完整对应所有真实对象", pageNumber=slide["pageNumber"])
    prototype = NativePrototype(
        id=f"prototype_{slide['slideId']}", name=recognition.name,
        slideId=slide["slideId"], pageNumber=slide["pageNumber"], role=role,
        roleReason=f"按原文件顺序确定（第 {slide['pageNumber']} 页）", transition=slide.get("transition", {}),
        activities=["cover"] if role == "cover" else ["summary"] if role == "ending" else list(BODY_ACTIVITIES),
        notes="clear", hiddenContent="keep",
    )
    choices = sorted(recognition.objects, key=lambda choice: (choice.readingOrder, choice.objectIndex))
    dynamic_orders = [choice.readingOrder for choice in choices if choice.usage == "dynamic"]
    if len(dynamic_orders) != len(set(dynamic_orders)):
        raise AppError(422, "template_reading_order", "可替换对象的阅读顺序必须唯一", pageNumber=slide["pageNumber"])
    for choice in choices:
        obj = observed[choice.objectIndex]
        declaration = declarations[obj["id"]]
        expected = "fixed" if declaration["kind"] == "fixed" else "dynamic"
        if choice.usage != expected:
            raise AppError(422, "template_named_boundary", "识别结果不能改变对象名称声明的固定或替换规则", objectName=obj["name"], expectedUsage=expected, pageNumber=slide["pageNumber"])
        if choice.usage == "fixed":
            prototype.objects.append(ObjectDisposition(target=native_target(obj), action="keep", name=obj["name"], semanticHint=declaration["hint"], example=native_example(obj), animations=obj["animations"], media=deepcopy(obj.get("mediaInfo"))))
            continue
        if choice.paragraph is not None or choice.run is not None:
            raise AppError(422, "template_named_range", "命名替换区域须为完整对象，请将固定文字拆到独立文本框", objectName=obj["name"])
        is_image = declaration["kind"] == "image"
        is_media = declaration["kind"] in {"audio", "video"}
        binary = is_image or is_media
        policy = text_policy(obj) if not binary else None
        if (binary and choice.sources != [declaration["kind"]]) or (not binary and any(field in {"image", "audio", "video"} for field in choice.sources)):
            raise AppError(422, "template_recognition_type", "内容来源与命名对象类型不一致", objectName=obj["name"])
        animations = obj["animations"]
        reveal = "answer" in choice.sources or choice.revealLabel
        entrance = any(animation["presetClass"] == "entr" for animation in animations)
        slot = _native_slot(obj,
            id=f"slot_{obj['id']}", name=obj["name"], semanticHint=declaration["hint"],
            example=native_example(obj), readingOrder=choice.readingOrder, animations=animations,
            kind=declaration["kind"], purpose=" / ".join(SOURCE_LABELS[field] for field in choice.sources),
            media=deepcopy(obj.get("mediaInfo")) if is_media else None,
            target=native_target(obj), sources=[NativeSource(field=field) for field in choice.sources],
            required=not any(field in {"answer", "imageLabel"} for field in choice.sources),
            minItems=1 if binary else 0, maxItems=1 if binary else 20,
            distribution="single" if binary else "paragraphs",
            operation=f"replace-{declaration['kind']}" if is_media else "fill-image" if is_image and obj["kind"] == "text" else "replace-image" if is_image else "replace-text",
            allowParagraphChange=policy["allowParagraphChange"] if policy else False,
            presentation="answer-reveal" if reveal else "native-entrance" if entrance else "initial",
            imageFit=choice.imageFit if is_image else "contain", imageTrim=False,
            imageAspectRatio=obj["frame"]["w"] / obj["frame"]["h"] if is_image else None,
            freezeAutoFit=obj.get("freezeAutoFit", False) if not binary else False,
        )
        if slot.kind == "text":
            slot.maxItems = policy["maxItems"]
        prototype.slots.append(slot)

    by_field = defaultdict(list)
    for slot in prototype.slots:
        for source in slot.sources:
            by_field[source.field].append((slot, source))
    for field, references in by_field.items():
        if field in {"heading", "task", "support"} and len(references) > 1:
            raise AppError(422, "template_recognition_distribution", "标题、任务、支架各只有一个值；并列区域应分配 content", field=field)
        cursor = 0
        for index, (slot, source) in enumerate(references):
            count = 1 if field in {"heading", "task", "support", "image", "imageLabel", "audio", "video"} else min(slot.maxItems, max(1, sum(bool(text.strip()) for text in slot.example.paragraphs)))
            source.start = cursor
            cursor += count
            if cursor > 200:
                raise AppError(422, "template_source_limit", "单页同类内容超过 200 条的处理上限", field=field)
            source.stop = cursor if field in {"heading", "task", "support", "image", "imageLabel", "audio", "video"} or index < len(references) - 1 else None
            if source.stop is None:
                slot.maxItems = min(slot.maxItems, 200 - source.start)
    for slot in prototype.slots:
        available = sum(source.stop - source.start if source.stop is not None else slot.maxItems for source in slot.sources)
        slot.maxItems = min(slot.maxItems, available)

    for choice in choices:
        if choice.labelObjectIndex is None:
            continue
        if choice.labelObjectIndex >= len(observed):
            raise AppError(422, "template_recognition_label", "图片说明未对应真实对象", objectIndices=[choice.objectIndex])
        image = next((slot for slot in prototype.slots if slot.kind == "image" and slot.target.objectId == observed[choice.objectIndex]["id"]), None)
        label = next((slot for slot in prototype.slots if slot.target.objectId == observed[choice.labelObjectIndex]["id"] and [source.field for source in slot.sources] == ["imageLabel"]), None)
        if image is None or label is None or any(slot.labelSlotId == label.id for slot in prototype.slots):
            raise AppError(422, "template_recognition_label", "图片与说明须在本页一一关联", objectIndices=[choice.objectIndex, choice.labelObjectIndex])
        image.labelSlotId = label.id
        label.sources[0].start = image.sources[0].start
        label.sources[0].stop = image.sources[0].stop
    label_modes = {slot.presentation == "answer-reveal" for slot in prototype.slots if any(source.field == "imageLabel" for source in slot.sources)}
    if len(label_modes) > 1:
        raise AppError(422, "template_label_visibility", "仅部分说明用于答案揭示时，将其余直接展示的说明分配为 content，保持图片 label 显隐一致", objectIndices=[choice.objectIndex for choice in choices if "imageLabel" in choice.sources])
    if len([slot for slot in prototype.slots if slot.kind == "image"]) > 20:
        raise AppError(422, "template_image_limit", "单页可替换图片最多 20 张")
    if role == "body" and not prototype.slots:
        raise AppError(422, "template_empty_body", "中间正文页须提供可替换区域", pageNumber=slide["pageNumber"])
    for slot in prototype.slots:
        if slot.kind == "text":
            slot.textCapacity = capacity(by_id[slot.target.objectId], slot)
    return NativePrototype.model_validate(prototype.model_dump())


def compile_bindings(template_id, name, scanned, recognitions):
    page_role(1, len(scanned["slides"]))
    if len(recognitions) != len(scanned["slides"]):
        raise AppError(422, "template_recognition_pages", "自动识别尚未完成全部源页面")
    pages = [compile_page(slide, RecognizedPage.model_validate(raw), role=page_role(slide["pageNumber"], len(scanned["slides"]))) for slide, raw in zip(scanned["slides"], recognitions, strict=True)]
    return bindings_for_prototypes(template_id, name, scanned["sourceSha256"], pages)
