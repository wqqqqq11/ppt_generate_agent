"""Compile student learning tasks into editable classroom pages. No speaker notes."""

import hashlib
import logging
import re
import unicodedata

from app.core.errors import AppError
from app.generation_schemas import CourseDraft, DraftPage
from app.schemas import Doc
from app.services.asset_library import builtin_library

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


def subject_alias_parts(text):
    """Keep every qualifier: parentheses may add synonyms, never erase a distinct subject."""
    text = normalize_subject_text(text)
    depth = 0
    for character in text:
        if character == "(":
            depth += 1
            if depth > 8:
                return None
        elif character == ")":
            depth -= 1
            if depth < 0:
                return None
    if depth or re.search(r"\(\s*\)", text):
        return None
    parts = [
        re.sub(r"^(?:a|an|the)\s+", "", part.strip()).strip(" .!?,;:。！？，；：")
        for part in re.split(r"[()]", text)
        if part.strip()
    ]
    return parts or None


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
    declared = subjects(visual.subject)
    if visual.assetKey in ANIMALS:
        declared.add(visual.assetKey)
    return declared


def validate_task(page, index, visuals):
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
    if activity.kind == "cover" and len(activity.content) > 1:
        raise AppError(422, "draft_invalid", "封面只保留主题与一句学习邀请", pageIndex=index)

    def normalized(value):
        return re.sub(r"[\W_]+", "", value.casefold())

    visible = [page.heading, activity.prompt, *activity.content, activity.responseFrame]
    if activity.kind in {"observe", "guided-practice", "check"}:
        for answer in activity.answer:
            key = normalized(answer)
            if any(
                key == normalized(line) or len(key) >= 8 and key in normalized(line)
                for line in visible
            ):
                raise AppError(
                    422,
                    "draft_invalid",
                    "答案提前出现在问题或语言支架中，请把完整答案只放入揭示步骤",
                    pageIndex=index,
                )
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


def legacy_content(draft):
    """Internal adapter for shared lesson/citation metadata, never the model contract."""
    return CourseDraft(
        pages=[
            DraftPage(
                heading=p.heading,
                paragraphs=[p.activity.prompt]
                if p.columns
                else [p.activity.prompt, *p.activity.content],
                notes="",
                columns=p.columns,
                rows=p.rows,
                formula=p.formula,
                citations=p.citations,
            )
            for p in draft.pages
        ]
    )


def alias_evidence(text, item):
    """Retrieve nonoverlapping alias mentions, including adjacent Chinese/English names."""
    aliases = {normalize_subject_text(tag) for tag in [item["key"], item["label"], *item["tags"]]}
    if item["key"] in ANIMALS:
        aliases.update(tag + "子" for tag in aliases.copy() if not tag.isascii())
    patterns = [
        r"(?<![a-z0-9])" + re.escape(tag) + r"(?![a-z0-9])" if tag.isascii() else re.escape(tag)
        for tag in sorted(aliases, key=lambda value: (-len(value), value))
    ]
    hits = []

    def matched(match):
        hits.append(match.group())
        return " "

    remainder = re.sub("|".join(patterns), matched, normalize_subject_text(text))
    return len(set(hits)), re.sub(r"[\W_]+", "", remainder)


def match_subject(visual):
    library = builtin_library()
    declared = subjects(visual.subject)
    if visual.assetKey:
        item = next((entry for entry in library if entry["key"] == visual.assetKey), None)
        if item is None or declared and declared != {item["key"]}:
            return None
        logger.info("asset_selected method=model_catalog asset_key=%s", item["key"])
        return item

    # Compatibility retrieval: subject evidence is required; query/label only rerank it.
    parts = subject_alias_parts(visual.subject)
    if parts is None or len(declared) > 1:
        return None
    candidates = []
    for item in library:
        if declared and item["key"] not in declared:
            continue
        evidence = [alias_evidence(part, item) for part in parts]
        subject_score = sum(hits for hits, _ in evidence)
        if not subject_score:
            continue
        if item["key"] in ANIMALS and any(not hits or remainder for hits, remainder in evidence):
            # Unknown animal qualifiers need model selection, never a guessed species.
            continue
        query_score, _ = alias_evidence(visual.query, item)
        label_score, _ = alias_evidence(visual.label, item)
        candidates.append((8 * subject_score + 2 * query_score + label_score, item))
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    if not candidates or len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
        logger.info(
            "asset_selection_unresolved method=alias_retrieval candidates=%s", len(candidates)
        )
        return None
    score, item = candidates[0]
    logger.info("asset_selected method=alias_retrieval asset_key=%s score=%s", item["key"], score)
    return item


def resolve_visual(visual, available):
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
    matched = match_subject(visual)
    return matched["asset"].model_dump(mode="json") if matched else None


def compose_classroom(document, outline, draft, materials):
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
            ref = resolve_visual(visual, available)
            if ref is None:
                logger.info(
                    "illustration_skipped page_id=%s image_index=%s source=%s",
                    page["id"],
                    offset,
                    "upload" if visual.imageBlockId else "catalog",
                )
                continue
            resolved.append((visual, ref))
        visuals = [visual for visual, _ in resolved]
        validate_task(source, index, visuals)
        if planned.studentAction and planned.activityType != activity.kind:
            raise AppError(
                422, "draft_invalid", "课堂活动必须遵守已确认的页面任务", pageIndex=index
            )
        page["notes"] = ""
        page["classroom"] = {
            "activity": activity.kind,
            "studentAction": planned.studentAction or activity.prompt,
            "materialSubjects": [visual.subject for visual in visuals],
        }
        if source.columns or source.formula:
            for element in page["elements"]:
                if element["type"] == "text" and element["role"] != "title":
                    element["visibility"] = "question" if activity.answer else "always"
            if activity.answer:
                original = next(
                    e for e in page["elements"] if e["type"] == "text" and e["role"] != "title"
                )
                answer = {
                    **original,
                    "id": page["id"] + "_answer",
                    "visibility": "answer",
                    "citationIds": [],
                    "blocks": [
                        {"id": page["id"] + "_answer_b", "runs": [{"text": line, "tone": "accent"}]}
                        for line in activity.answer
                    ],
                    "slotId": None,
                    "frameOverride": None,
                }
                # The answer uses the same registered region as the question caption/body.
                answer["slotId"] = original["slotId"]
                original["slotId"] = None
                original["frameOverride"] = (
                    {"x": 76, "y": 600, "w": 1128, "h": 60}
                    if source.columns
                    else {"x": 100, "y": 405, "w": 1080, "h": 185}
                )
                page["elements"].append(answer)
            continue
        old_main = next(e for e in page["elements"] if e["id"] == page["id"] + "_main")
        page["elements"] = []

        def text(
            slot,
            value,
            role="body",
            visibility="always",
            element_id=None,
            target=page,
            citation_ids=old_main["citationIds"],
        ):
            if not value:
                return
            lines = value if isinstance(value, list) else [value]
            identifier = element_id or target["id"] + "_" + slot
            target["elements"].append(
                {
                    "id": identifier,
                    "slotId": slot,
                    "type": "text",
                    "role": role,
                    "origin": "generated",
                    "lastEditedBy": "agent",
                    "visibility": visibility,
                    "blocks": [
                        {
                            "id": identifier + f"_b{i}",
                            "runs": [
                                {"text": line, "tone": "accent" if slot == "answer" else "default"}
                            ],
                        }
                        for i, line in enumerate(lines)
                    ],
                    "citationIds": citation_ids if slot == "main" else [],
                }
            )

        page["layoutId"] = (
            "lesson-gallery"
            if len(visuals) > 1
            else "lesson-model"
            if activity.content and visuals
            else "lesson-focus"
            if visuals
            else "lesson-board"
        )
        text("title", source.heading, "title")
        text("main", activity.prompt)
        for offset, line in enumerate(activity.content):
            text(f"content{offset + 1}", line)
        text(
            "response",
            activity.responseFrame,
            visibility="question"
            if activity.answer
            or any(visual.label for visual in visuals)
            and activity.kind in {"observe", "check", "guided-practice"}
            else "always",
        )
        text("answer", activity.answer, visibility="answer")
        for offset, (visual, ref) in enumerate(resolved, start=1):
            if ref["id"] not in {a["id"] for a in data["assets"]}:
                data["assets"].append(ref)
            slot = f"visual{offset}"
            page["elements"].append(
                {
                    "id": page["id"] + "_" + slot,
                    "slotId": slot,
                    "role": "image",
                    "type": "image",
                    "origin": "generated",
                    "lastEditedBy": "agent",
                    "assetId": ref["id"],
                    "alt": visual.subject,
                    "purpose": "instructional",
                }
            )
            text(
                f"label{offset}",
                visual.label,
                visibility="answer"
                if activity.kind in {"observe", "check", "guided-practice"}
                else "always",
            )
    data["spec"]["layoutSetRef"] = {"id": "classroom-board", "version": "1.0.0"}
    data["styleSetRef"] = {"id": "classroom-styles", "version": "1.0.0"}
    return Doc.model_validate(data)


def expanded_presentation(document):
    """Deterministic question/reveal slides; hidden answers never leak onto question slides."""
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
            clone = {
                **page,
                "id": identifier(page["id"] + ":" + phase),
                "notes": "" if page.get("classroom") else page["notes"],
                "elements": [],
            }
            element_ids = {}
            for element in page["elements"]:
                if element["visibility"] not in {"always", phase}:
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
    return Doc.model_validate(data), mapping
