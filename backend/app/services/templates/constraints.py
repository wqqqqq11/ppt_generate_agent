"""Native facts shared by binding compilation and model input preparation."""

from app.core.errors import AppError
from app.schemas.native_template import NativeSlot, NativeSource, NativeTarget
from app.services.pptx.capacity import capacity


def text_policy(obj):
    allow_change = (
        not obj.get("richText")
        and all(animation["scope"] == "object" for animation in obj["animations"])
        and all(style == obj["styles"][0] for style in obj["styles"])
    )
    probe = NativeSlot(
        id=f"slot_{obj['id']}", name=obj["name"], kind="text", purpose="容量约束",
        target=NativeTarget(objectId=obj["id"], objectSha256=obj["sha256"]),
        sources=[NativeSource(field="content")], maxItems=20, allowParagraphChange=allow_change,
    )
    cap = capacity(obj, probe)
    maximum = min(20, cap["lines"], 20 if allow_change else len(obj["paragraphs"]))
    minimum = 0 if allow_change else len(obj["paragraphs"])
    if maximum < max(1, minimum) or cap["unitsPerLine"] < 1:
        raise AppError(422, "template_text_capacity", "原生文字区域容量不足以保持段落结构，请在源模板整理", objectId=obj["id"], objectName=obj["name"], requiredItems=minimum, maxItems=maximum)
    return {
        "allowParagraphChange": allow_change, "minItems": minimum, "maxItems": maximum,
        "paragraphCount": len(obj["paragraphs"]),
        "capacity": {key: cap[key] for key in ("unitsPerLine", "lines", "heightPt", "lineHeightPt", "paragraphAfterPt")},
    }


def presentation_policy(obj):
    entrances = [animation for animation in obj["animations"] if animation["presetClass"] == "entr"]
    steps = [animation.get("clickStep") for animation in entrances]
    return {
        "entranceSteps": sorted({step for step in steps if step is not None}),
        "orderKnown": all(step is not None for step in steps),
        "answerRevealSupported": bool(entrances) and all(step is not None for step in steps)
        and all(animation["scope"] == "object" and not animation["interactive"] and animation["presetClass"] == "entr" for animation in obj["animations"]),
    }
