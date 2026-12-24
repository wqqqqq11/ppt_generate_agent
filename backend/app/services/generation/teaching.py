"""Teaching task assembly and source validation, independent of visual layout."""

import re
import unicodedata
from typing import TYPE_CHECKING

from pydantic import ValidationError

from app.core.errors import AppError
from app.schemas.generation import ClassroomDraftPage, LearningActivity, PlannedPageContent, answer_is_visible

if TYPE_CHECKING:
    from app.schemas.native_planning import NativeBlueprint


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


def validate_task(page, index, visuals, *, blueprint=None, media_prototype=None):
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
    available_media = set()
    media_prototype = media_prototype or getattr(blueprint, "prototype", None)
    if media_prototype is not None:
        available_media.update(item.kind for item in blueprint.teaching.media if item.kind in {"audio", "video"})
        available_media.update(rule.media.kind for rule in media_prototype.objects if rule.media is not None)
    media_instructions = {
        "video": r"watch (?:the |this )?video|观看视频|播放视频|看视频",
        "audio": r"播放(?:音频|录音)|听(?:音频|录音|歌曲|音乐)|listen to (?:the |this )?(?:recording|audio|song|music)",
    }
    for kind, pattern in media_instructions.items():
        if kind not in available_media and any(re.search(pattern, text, re.I) for text in displayed):
            raise AppError(422, "draft_invalid", "教学指令引用了本页尚未规划或模板不具备的音视频", pageIndex=index, mediaKind=kind)
    if not available_media and any(re.search(r"点击播放", text) for text in displayed):
        raise AppError(422, "draft_invalid", "本页没有可对应的音视频播放对象", pageIndex=index)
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


def assemble_page(content: PlannedPageContent, blueprint: "NativeBlueprint"):
    teaching = blueprint.teaching
    def mismatch(message, field):
        raise AppError(422, "page_plan_mismatch", message, pageId=blueprint.pageId, pageIndex=blueprint.pageIndex, field=field)

    if content.pageId != blueprint.pageId:
        mismatch("正文页面标识必须遵守已确认编排", "pageId")
    if len(content.content) != len(teaching.firstDisplay.content):
        mismatch("正文必须逐条覆盖已规划的首次展示内容", "content")
    if len(content.answer) != len(teaching.answerPlan):
        mismatch("答案数量必须遵守编排；不揭示答案的页面不得生成 answer", "answer")
    actual_kind = "table" if content.columns else "formula" if content.formula else "text"
    if actual_kind != teaching.contentKind:
        mismatch("页面内容类型必须遵守编排", "contentKind")
    try:
        page = ClassroomDraftPage(
            heading=blueprint.title,
            activity=LearningActivity(kind=blueprint.activityType, prompt=teaching.firstDisplay.prompt, content=content.content, responseFrame=teaching.firstDisplay.support, answer=content.answer, materials=[item.visual.model_copy(deep=True) for item in blueprint.materials]),
            columns=content.columns, rows=content.rows, formula=content.formula, citations=content.citations,
        )
    except ValidationError as error:
        raise AppError(422, "draft_invalid", "页面内容未通过现有课堂规则", pageId=blueprint.pageId, pageIndex=blueprint.pageIndex, issues=error.errors(include_input=False, include_context=False, include_url=False)) from error
    validate_task(page, blueprint.pageIndex, [item.visual for item in blueprint.materials], blueprint=blueprint)
    return page
