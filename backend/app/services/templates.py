"""Deterministic page composition; the model supplies content and image intent only."""

import logging

from app.schemas import Doc
from app.services.asset_library import builtin_library, match_builtin

logger = logging.getLogger("ppt_agent.templates")


def apply_template(document, request, outline, draft):
    english = "英语" in outline.subject or "english" in outline.subject.lower()
    if request.templateId == "teaching-basic" or (request.templateId == "auto" and not english):
        return document
    data = document.model_dump(mode="json")
    for page, planned, content in zip(data["pages"], outline.pages, draft.pages, strict=True):
        if page["layoutId"] in {"table", "formula"}:
            continue
        visual = next((e for e in page["elements"] if e["type"] == "image"), None)
        selected = None
        if not visual:
            query = content.imageQuery or " ".join(
                [planned.title, planned.summary, *content.paragraphs]
            )
            selected = match_builtin(query)
            if planned.kind == "cover" and not selected:
                selected = match_builtin(outline.topic) or next(
                    item for item in builtin_library() if item["key"] == "classroom"
                )
            if selected:
                ref = selected["asset"].model_dump(mode="json")
                if ref["id"] not in {a["id"] for a in data["assets"]}:
                    data["assets"].append(ref)
                visual = {
                    "id": page["id"] + "_illustration",
                    "type": "image",
                    "slotId": "visual",
                    "role": "image",
                    "assetId": ref["id"],
                    "alt": selected["label"],
                    "origin": "generated",
                    "lastEditedBy": "agent",
                    "purpose": "decorative" if planned.kind == "cover" else "instructional",
                }
                page["elements"].append(visual)
                logger.info("illustration_selected page_id=%s asset_id=%s", page["id"], ref["id"])
            elif content.imageQuery:
                page["notes"] += "\n配图待补充：本轮内置素材没有匹配到该页需要的图片。"
                logger.info("illustration_missing page_id=%s fallback=text_layout", page["id"])
        if planned.kind == "cover":
            page["layoutId"] = "english-cover"
        elif planned.kind == "summary":
            page["layoutId"] = "english-summary"
        elif any(
            word in planned.title.lower() for word in ["目标", "objectives", "learning goals"]
        ):
            page["layoutId"] = "english-objectives" if visual else "english-practice"
        elif planned.kind == "dialogue" and visual:
            page["layoutId"] = "english-dialogue"
        elif visual:
            page["layoutId"] = "english-picture"
        else:
            page["layoutId"] = "english-practice"
        # Wide practice/summary layouts intentionally have no illustration slot.
        if page["layoutId"] in {"english-summary", "english-practice"} and visual:
            page["elements"].remove(visual)
    data["spec"]["layoutSetRef"] = {"id": "english-studio", "version": "1.0.0"}
    data["styleSetRef"] = {"id": "classroom-styles", "version": "1.0.0"}
    used = {e["assetId"] for p in data["pages"] for e in p["elements"] if e["type"] == "image"}
    data["assets"] = [a for a in data["assets"] if a["id"] in used]
    logger.info(
        "template_selected template_id=english-studio page_count=%s asset_count=%s",
        len(data["pages"]),
        len(data["assets"]),
    )
    return Doc.model_validate(data)
