"""Infer object semantics inside server-assigned page roles."""

from collections import Counter

from app.core.errors import AppError
from app.schemas.template_recognition import RecognizedObject, RecognizedPage
from app.services.templates.constants import page_role
from app.services.templates.constraints import presentation_policy, text_policy
from app.services.templates.naming import validate_named_slide


def complete_recognition(slide, choices):
    """Hydrate model choices with native boundaries and deterministic sources."""
    declarations = validate_named_slide(slide)
    expected = {index for index, obj in enumerate(slide["objects"]) if declarations[obj["id"]]["kind"] != "fixed"}
    counts = Counter(choice.objectIndex for choice in choices.objects)
    if set(counts) != expected or any(count != 1 for count in counts.values()):
        raise AppError(422, "template_recognition_objects", "识别结果须完整且仅对应可替换对象", pageNumber=slide["pageNumber"], objectIndices=sorted(expected - set(counts) | {index for index in expected if counts[index] > 1}), invalidObjectIndices=sorted(set(counts) - expected))
    by_index = {choice.objectIndex: choice for choice in choices.objects}
    result = []
    for index, obj in enumerate(slide["objects"]):
        kind = declarations[obj["id"]]["kind"]
        if kind == "fixed":
            result.append(RecognizedObject(objectIndex=index, usage="fixed", readingOrder=index))
            continue
        raw = by_index[index].model_dump()
        if kind != "text":
            if raw["sources"] and raw["sources"] != [kind]:
                raise AppError(422, "template_recognition_type", "素材来源必须与对象声明类型一致", objectId=obj["id"], objectName=obj["name"], objectIndices=[index])
            raw["sources"] = [kind]
        elif not raw["sources"] or any(field in {"image", "audio", "video"} for field in raw["sources"]):
            raise AppError(422, "template_recognition_type", "文字对象须选择真实文字来源", objectId=obj["id"], objectName=obj["name"], objectIndices=[index])
        if kind in {"audio", "video"} and (raw["labelObjectIndex"] is not None or raw["revealLabel"] or raw["imageFit"] != "contain"):
            raise AppError(422, "template_recognition_type", "音视频对象不能配置图片说明或裁切", objectIndices=[index], objectId=obj["id"], objectName=obj["name"])
        result.append(RecognizedObject(**raw, usage="dynamic"))
    return RecognizedPage(**choices.model_dump(exclude={"objects"}), objects=result)


def _media_summary(media):
    def conditions(items):
        return [{key: item[key] for key in ("kind", "objectIds", "timingNodeIds") if key in item} for item in items]
    return {
        "kind": media["kind"], "hasPoster": bool(media.get("poster")),
        "playback": [{"kind": record["kind"], "targetKind": record.get("targetKind"), "timing": record.get("timing", {}), "conditions": conditions(record.get("conditions", [])),
                      "context": [{"kind": item["kind"], "timing": item.get("timing", {}), "conditions": conditions(item.get("conditions", []))} for item in record.get("context", [])]} for record in media.get("playback", [])],
    }


def recognition_context(name, scanned, page_index):
    slide = scanned["slides"][page_index]
    declarations = validate_named_slide(slide)
    facts, fixed = [], []
    for index, obj in enumerate(slide["objects"]):
        declaration = declarations[obj["id"]]
        record = {
            "objectIndex": index, "name": obj["name"], "authorDeclaration": declaration,
            "kind": obj["kind"], "description": obj.get("description", ""),
            "paragraphs": obj["paragraphs"], "frame": obj["frame"],
            "fontSizesPt": [style.get("fontSizePt") for style in obj["styles"]],
            "richText": obj.get("richText", []), "hidden": obj["hidden"],
        }
        if declaration["kind"] == "fixed":
            fixed.append(record)
            continue
        presentation = presentation_policy(obj)
        record.update(presentation=presentation, limitations=obj["limitations"])
        if declaration["kind"] == "text":
            try:
                policy = text_policy(obj)
            except AppError as error:
                error.details["pageNumber"] = slide["pageNumber"]
                raise
            allowed = ["heading", "task", "content", "support", "imageLabel"] + (["answer"] if presentation["answerRevealSupported"] else [])
            record["constraints"] = {**policy, "allowedSources": allowed, "singleSources": [field for field in allowed if field in {"content", "answer"} or policy["minItems"] <= 1]}
        if obj.get("mediaInfo"):
            record["media"] = _media_summary(obj["mediaInfo"])
        facts.append(record)
    return {
        "templateName": name, "pageNumber": slide["pageNumber"], "pageCount": len(scanned["slides"]),
        "pageRole": page_role(slide["pageNumber"], len(scanned["slides"])),
        "canvas": {"widthEmu": scanned["widthEmu"], "heightEmu": scanned["heightEmu"]},
        "limitations": slide["limitations"], "notes": slide["notes"][:4000], "inheritedText": slide.get("inheritedText", []),
        "pageOverview": [{"pageNumber": page["pageNumber"], "texts": [obj["text"][:160] for obj in page["objects"] if obj["text"].strip()][:8]} for page in scanned["slides"]],
        "objects": facts, "fixedObjects": fixed,
    }
