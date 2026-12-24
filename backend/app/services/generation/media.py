"""Validate teaching media requirements against immutable native capabilities."""

import re

from pydantic import ValidationError

from app.core.errors import AppError
from app.schemas.generation import GeneratedMediaPlan

MEDIA_KINDS = {"image", "audio", "video"}


def duration_window(slot):
    """Use only explicit media-node durations; never infer file length or a clock."""
    if slot.kind not in {"audio", "video"}:
        return None
    minimum, maximum = (4, 15) if slot.kind == "video" else (1, 360)
    native = []
    for node in (slot.media.playback if slot.media is not None else []):
        duration = node.get("timing", {}).get("dur", "")
        if node.get("kind") == slot.kind and isinstance(duration, str) and len(duration) <= 10 and duration.isascii() and duration.isdigit() and int(duration) > 0:
            native.append(int(duration) / 1000)
    return {"min": minimum, "max": min(maximum, min(native)) if native else maximum, "nativeMaxSeconds": min(native) if native else None}


def validate_media_activity(texts, intents, prototype, page_index):
    available = {item.kind for item in intents if item.kind in {"audio", "video"}}
    available.update(rule.media.kind for rule in prototype.objects if rule.media is not None)
    patterns = {
        "video": r"watch (?:the |this )?video|观看视频|播放视频|看视频",
        "audio": r"播放(?:音频|录音)|听(?:音频|录音|歌曲|音乐)|listen to (?:the |this )?(?:recording|audio|song|music)",
    }
    for kind, pattern in patterns.items():
        if kind not in available and any(re.search(pattern, text, re.I) for text in texts):
            raise AppError(422, "native_media_plan", "教学任务引用了本页未规划或模板不具备的媒体", pageIndex=page_index, mediaKind=kind)
    if not available and any("点击播放" in text for text in texts):
        raise AppError(422, "native_media_plan", "本页没有可对应的音视频播放对象", pageIndex=page_index)


def validate_media_intents(intents, prototype, page_index):
    slots = {slot.id: slot for slot in prototype.slots if slot.kind in MEDIA_KINDS}
    covered, objects, sources = set(), set(), set()
    for intent in intents:
        slot = slots.get(intent.slotId)
        if slot is None:
            raise AppError(422, "native_media_plan", "媒体需求未对应本页可替换区域", pageIndex=page_index, slotId=intent.slotId)
        expected = (slot.kind, slot.target.objectId, slot.sources[0].start)
        if (intent.kind, intent.objectId, intent.sourceIndex) != expected or len(slot.sources) != 1:
            raise AppError(422, "native_media_plan", "媒体类型、对象或来源索引与模板绑定不一致", pageIndex=page_index, slotId=slot.id, expected=expected)
        if slot.id in covered or intent.objectId in objects or (intent.kind, intent.sourceIndex) in sources:
            raise AppError(422, "native_media_plan", "同一媒体区域、对象或来源不能重复规划", pageIndex=page_index, slotId=slot.id)
        window = duration_window(slot)
        if window is not None and window["max"] < window["min"]:
            raise AppError(422, "native_media_plan", "模板显式播放窗口短于当前素材支持的最小时长，请调整源模板", pageIndex=page_index, slotId=slot.id, durationWindow=window)
        covered.add(slot.id)
        objects.add(intent.objectId)
        sources.add((intent.kind, intent.sourceIndex))
    for slot in slots.values():
        if (slot.required or slot.minItems or slot.empty == "reject") and slot.id not in covered:
            raise AppError(422, "native_media_plan", "必填媒体区域缺少明确的教学用途和素材需求", pageIndex=page_index, slotId=slot.id, objectId=slot.target.objectId)


def validate_generated_audio(teaching, page_index):
    """Apply current capabilities while allowing immutable legacy plans to load."""
    for item in teaching.media:
        if item.kind == "audio":
            try:
                GeneratedMediaPlan.model_validate(item.model_dump(mode="json"))
            except ValidationError as error:
                raise AppError(422, "native_media_plan", "动态音频仅支持带完整歌词的教学歌曲，不规划纯音乐、无歌词伴奏或朗读对白；请按教学目标重新规划本区域", pageIndex=page_index, slotId=item.slotId, objectId=item.objectId) from error


def validate_media_plan(teaching, prototype, page_index):
    validate_media_intents(teaching.media, prototype, page_index)
    by_slot = {slot.id: slot for slot in prototype.slots}
    for item in teaching.media:
        window = duration_window(by_slot[item.slotId])
        if window is not None and (item.targetDurationSeconds is None or not window["min"] <= item.targetDurationSeconds <= window["max"]):
            raise AppError(422, "native_media_duration", "目标时长超过接口能力或模板显式播放窗口", pageIndex=page_index, slotId=item.slotId, durationWindow=window, actual=item.targetDurationSeconds)
    image_indices = {item.sourceIndex for item in teaching.media if item.kind == "image"}
    if image_indices != set(range(len(teaching.materials))):
        missing = next((item for item in teaching.media if item.kind == "image" and item.sourceIndex >= len(teaching.materials)), None)
        raise AppError(422, "native_media_plan", "图片需求必须逐项对应 materials 中的图片内容，不能漏项或增加未绑定图片", pageIndex=page_index, **({"slotId": missing.slotId} if missing else {}))


def media_values(teaching):
    result = {}
    for kind in ("audio", "video"):
        items = [item for item in teaching.media if item.kind == kind]
        values = [None] * (max((item.sourceIndex for item in items), default=-1) + 1)
        for item in items:
            values[item.sourceIndex] = item
        result[kind] = values
    return result


def pending_requirements(teaching, prepared, page_index, media_assets=()):
    available = set()
    previous_index = -1
    for index, item in enumerate(prepared):
        source_index = item.sourceIndex if item.sourceIndex is not None else index
        if source_index <= previous_index or source_index in available or source_index >= len(teaching.materials) or item.visual.model_dump(exclude={"assetKey"}) != teaching.materials[source_index].model_dump(exclude={"assetKey"}):
            raise AppError(409, "native_material_plan_changed", "图片资产绑定与素材需求不一致", pageIndex=page_index, imageIndex=source_index)
        available.add(source_index)
        previous_index = source_index
    covered = set()
    requirements = {item.slotId: item for item in teaching.media if item.kind != "image"}
    for item in media_assets:
        requirement = requirements.get(item.slotId)
        if requirement is None or item.slotId in covered or (item.kind, item.objectId, item.sourceIndex) != (requirement.kind, requirement.objectId, requirement.sourceIndex):
            raise AppError(409, "native_material_plan_changed", "音视频资产与确认的对象绑定不一致", pageIndex=page_index, slotId=item.slotId)
        covered.add(item.slotId)
    return [item.model_copy(deep=True) for item in teaching.media if (item.kind == "image" and item.sourceIndex not in available) or (item.kind != "image" and item.slotId not in covered)]


def pending_media(preflight):
    return [{"pageId": page.pageId, "pageNumber": page.pageIndex + 1, **item.model_dump(mode="json")} for page in preflight.pages for item in page.pendingMedia]


def require_materials_ready(preflight):
    pending = pending_media(preflight)
    if pending:
        raise AppError(409, "native_materials_pending", "大纲素材尚未完整取回，不能发布含示例或缺失素材的课件", pendingMedia=pending)
