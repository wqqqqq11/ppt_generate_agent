"""Compile student learning tasks into editable classroom pages. No speaker notes."""

import hashlib
import logging
import re
import unicodedata

from app.core.errors import AppError
from app.schemas.document import Doc
from app.schemas.generation import answer_is_visible
from app.services.definitions import get_catalog, validate_document_template
from app.services.template_binding import compile_bindings
from app.services.timelines import page_timeline, resolve_timelines

logger = logging.getLogger("ppt_agent.assets")

ANIMALS = {
    "dog": ("dog", "dogs", "狗"),
    "duck": ("duck", "ducks", "鸭"),
    "bear": ("bear", "bears", "熊"),
    "cat": ("cat", "cats", "猫"),
    "pig": ("pig", "pigs", "猪"),
    "monkey": ("monkey", "monkeys", "猴"),
}


def normalize_subject_text(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).casefold()).strip()


def subjects(text):
    text = normalize_subject_text(text)
    return {
        key
        for key, tags in ANIMALS.items()
        if any(
            (
                re.search(r"(?<![a-z0-9])" + re.escape(tag) + r"(?![a-z0-9])", text)
                if tag.isascii()
                else tag in text
            )
            for tag in tags
        )
    }


def visual_subjects(visual):
    return subjects(visual.subject)


def validate_task(page, index, visuals, *, blueprint=None):
    activity = page.activity
    displayed = [
        page.heading,
        activity.prompt,
        *activity.content,
        activity.responseFrame,
        *activity.answer,
        *[visual.label for visual in visuals],
    ]
    teacher_script = r"(?:^|\s)(?:T|S|Teacher|Student|教师|学生|老师)\s*[:：]|教师(?:引导|播放|巡视|提问|组织)|设计意图|学情分析|教材分析|教学反思"
    if any(re.search(teacher_script, text, re.I) for text in displayed):
        raise AppError(
            422, "draft_invalid", "投屏内容包含教师脚本，请改为学生任务与目标语言", pageIndex=index
        )
    if any(len(re.findall(r"(?:^|\s)[A-Za-z]{1,20}:\s", line)) > 1 for line in activity.content):
        raise AppError(
            422, "draft_invalid", "每条对话只保留一位角色的一句发言，请分开呈现", pageIndex=index
        )
    if any(
        re.search(
            r"watch (?:the |this )?video|播放(?:视频|音频|录音)|点击播放|listen to (?:the |this )?recording",
            text,
            re.I,
        )
        for text in displayed
    ):
        raise AppError(
            422,
            "draft_invalid",
            "本轮没有可播放的音视频资源，请改为可直接实施的图文活动",
            pageIndex=index,
        )
    if any(
        label in page.heading for label in ("师生问答示范", "教学过程", "教学重难点", "教学目标")
    ):
        raise AppError(422, "draft_invalid", "页面标题应直接面向学生", pageIndex=index)

    visible = [page.heading, activity.prompt, *activity.content, activity.responseFrame]
    if blueprint and blueprint.teaching.labelVisibility == "initial":
        visible.extend(visual.label for visual in visuals if visual.label)
    revealed = list(activity.answer)
    if blueprint and blueprint.teaching.labelVisibility == "answer":
        revealed.extend(visual.label for visual in visuals if visual.label)
    if (activity.kind in {"observe", "guided-practice", "check"} or blueprint and blueprint.teaching.answerReveal) and answer_is_visible(revealed, visible):
        raise AppError(422, "draft_invalid", "答案提前出现在问题或语言支架中，请把完整答案只放入揭示步骤", pageIndex=index)
    for visual in visuals:
        if len(visual_subjects(visual)) > 1:
            raise AppError(
                422,
                "draft_invalid",
                "每张教学图片需要明确对应一个主体，多主体分别绑定图片",
                pageIndex=index,
            )
        if subjects(visual.label) - visual_subjects(visual):
            raise AppError(422, "draft_invalid", "图片标签与所声明主体不一致", pageIndex=index)
    if visuals and len(activity.materials) == 1:
        declared = visual_subjects(visuals[0])
        assertions = set()
        for text in [*activity.content, *activity.answer]:
            for animal in ANIMALS:
                if (
                    re.search(
                        r"(?:it['’]s|it is|this is|that['’]s|that is)\s+(?:an?\s+)?"
                        + animal
                        + r"\b",
                        text,
                        re.I,
                    )
                    or text.strip().lower() == animal
                ):
                    assertions.add(animal)
        if declared and assertions - declared:
            raise AppError(
                422,
                "draft_invalid",
                "同一图片配入了其他动物的肯定回答，请拆分活动或分别配图",
                pageIndex=index,
            )


def resolve_visual(visual, available, asset_choices=None):
    if asset_choices is not None:
        return asset_choices.get(visual.assetKey)
    if visual.imageBlockId:
        item = available.get(visual.imageBlockId)
        if not item or item[1]["type"] != "image":
            return None
        material, block = item
        return {
            "id": block["assetId"],
            "sha256": block["sha256"],
            "mediaType": block["mediaType"],
            "source": f"上传资料 {material.filename}"[:160],
            "license": "用户上传，仅限当前共享工作空间使用",
            "allowedUses": ["display", "export"],
        }
    return None


def compose_classroom(
    document, outline, draft, materials, asset_choices=None, catalog=None, *, asset_sizes=None, blueprints=None
):
    catalog = catalog or get_catalog(document.spec.templateId)
    data = document.model_dump(mode="json")
    available = {
        block["id"]: (material, block)
        for material in materials
        for block in material.parsed["blocks"]
    }
    for index, (page, planned, source) in enumerate(
        zip(data["pages"], outline.pages, draft.pages, strict=True)
    ):
        activity = source.activity
        resolved = []
        for offset, visual in enumerate(activity.materials, start=1):
            ref = resolve_visual(visual, available, asset_choices)
            if ref is None:
                raise AppError(
                    422,
                    "template_material_unbound",
                    "教学图片未能绑定到本轮允许的素材，不能静默删除",
                    pageIndex=index,
                    imageIndex=offset,
                    subject=visual.subject,
                )
            ref = {**ref, **(asset_sizes or {}).get(ref["id"], {})}
            resolved.append((visual, ref))
        visuals = [visual for visual, _ in resolved]
        blueprint = blueprints[index] if blueprints is not None else None
        validate_task(source, index, visuals, blueprint=blueprint)
        if planned.studentAction and planned.activityType != activity.kind:
            raise AppError(
                422, "draft_invalid", "课堂活动必须遵守已确认的页面任务", pageIndex=index
            )
        page["notes"] = ""
        page["classroom"] = {
            "activity": activity.kind,
            "studentAction": blueprint.teaching.firstDisplay.prompt if blueprint else planned.studentAction or activity.prompt,
            "materialSubjects": [visual.subject for visual in visuals],
        }
        old_ids = {element["id"] for element in page["elements"]}
        page["layoutId"], page["elements"] = compile_bindings(source, resolved, page["id"], catalog, blueprint=blueprint)
        # The teaching task carries the page evidence; remap claims after changing physical slots.
        target = next(
            (e for e in page["elements"] if e["type"] == "text" and e["role"] != "title"),
            page["elements"][0],
        )
        for citation in data["citations"]:
            if citation["elementId"] in old_ids:
                citation.update(elementId=target["id"], claimId=target["id"], blockId=None)
                target["citationIds"].append(citation["id"])
        for _, ref in resolved:
            if ref["id"] not in {asset["id"] for asset in data["assets"]}:
                data["assets"].append(
                    {key: value for key, value in ref.items() if key not in {"width", "height"}}
                )
    result = resolve_timelines(Doc.model_validate(data), catalog)
    validate_document_template(result, catalog)
    return result


def expanded_presentation(document, catalog=None):
    """Deterministic question/reveal slides; hidden answers never leak onto question slides."""
    catalog = catalog or get_catalog(document.spec.templateId)
    document = resolve_timelines(document, catalog)
    validate_document_template(document, catalog)
    data = document.model_dump(mode="json")
    source_pages = data["pages"]
    if not any(e["visibility"] != "always" for p in source_pages for e in p["elements"]):
        return document, []
    pages, plans, citations, mapping = [], [], [], []
    original_plan = {p["id"]: p for p in data["contentPlan"]["pages"]}
    original_citations = data["citations"]

    def identifier(value):
        return "step_" + hashlib.sha256(value.encode()).hexdigest()[:28]

    first_ids = {p["id"]: identifier(p["id"] + ":question") for p in source_pages}
    for page in source_pages:
        phases = (
            ["question", "answer"]
            if any(e["visibility"] == "answer" for e in page["elements"])
            else ["question"]
        )
        for phase in phases:
            preset = catalog["animations"]["presets"][catalog["layoutAnimations"][page["layoutId"]]]
            visible = preset["initialVisibility" if phase == "question" else "revealedVisibility"]
            clone = {
                **page,
                "id": identifier(page["id"] + ":" + phase),
                "notes": "" if page.get("classroom") else page["notes"],
                "elements": [],
                "timeline": None,
            }
            element_ids = {}
            for element in page["elements"]:
                if element["visibility"] not in visible:
                    continue
                new_id = identifier(element["id"] + ":" + phase)
                element_ids[element["id"]] = new_id
                copied = {**element, "id": new_id, "visibility": "always", "citationIds": []}
                if copied["type"] == "text":
                    copied["blocks"] = [
                        {**block, "id": identifier(block["id"] + ":" + phase)}
                        for block in element["blocks"]
                    ]
                clone["elements"].append(copied)
            for citation in original_citations:
                if citation["elementId"] in element_ids:
                    copied = {
                        **citation,
                        "id": identifier(citation["id"] + ":" + phase),
                        "elementId": element_ids[citation["elementId"]],
                        "claimId": element_ids.get(
                            citation["claimId"], element_ids[citation["elementId"]]
                        ),
                        "blockId": None,
                    }
                    citations.append(copied)
                    next(e for e in clone["elements"] if e["id"] == copied["elementId"])[
                        "citationIds"
                    ].append(copied["id"])
            pages.append(clone)
            plans.append(
                {
                    **original_plan[page["id"]],
                    "id": clone["id"],
                    "dependsOnPageIds": [
                        first_ids[i] for i in original_plan[page["id"]]["dependsOnPageIds"]
                    ],
                }
            )
            mapping.append({"sourcePageId": page["id"], "slideNumber": len(pages), "phase": phase})
    if len(pages) > 40:
        raise AppError(422, "presentation_limit", "分步展示超过 40 页，请减少活动页或答案步骤")
    data.update(pages=pages, citations=citations)
    data["contentPlan"]["pages"] = plans
    result = Doc.model_validate(data)
    for page in result.pages:
        page.timeline = page_timeline(page, catalog, reveal=False)
    return result, mapping
