"""Deterministic page composition; the model supplies content and image intent only."""

import logging

from app.schemas import Doc

logger = logging.getLogger("ppt_agent.templates")


def apply_template(document, request, outline, draft):
    english = "英语" in outline.subject or "english" in outline.subject.lower()
    if request.templateId == "teaching-basic" or (request.templateId == "auto" and not english):
        return document
    data = document.model_dump(mode="json")
    for page, planned, _content in zip(data["pages"], outline.pages, draft.pages, strict=True):
        if page["layoutId"] in {"table", "formula"}:
            continue
        visual = next((e for e in page["elements"] if e["type"] == "image"), None)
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
