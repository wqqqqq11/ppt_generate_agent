"""Small model-facing contracts; document geometry and identifiers stay server-owned."""

import re

from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_serializer, model_validator

from app.schemas.common import Id, Model, Short

Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
MIN_PAGES = 3
MAX_PAGES = 200

# Shared by persisted-plan validation and page-specific generation contracts.
ACTIVITY_TASK_TYPES = {
    "cover": ("introduce",), "observe": ("observe", "read-aloud"),
    "model": ("demonstrate", "read-aloud"), "explain": ("explain", "demonstrate"),
    "guided-practice": ("practice",), "pair-practice": ("practice", "discuss"),
    "check": ("check",), "summary": ("summarize",),
}
DIRECT_DISPLAY_TASK_TYPES = frozenset({"introduce", "demonstrate", "read-aloud", "explain", "discuss", "summarize"})
DIRECT_DISPLAY_ACTIVITIES = frozenset({"cover", "model", "summary"})


class TextbookSelection(Model):
    libraryId: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    unit: Annotated[str, StringConstraints(pattern=r"^unit-[0-9]{2,20}$")]


class TextbookUnitView(Model):
    code: str
    title: str
    pdfPageStart: int
    pdfPageEnd: int
    imageCount: int
    available: bool
    unavailableReason: str | None = None


class TextbookView(Model):
    id: str
    title: str
    subject: str
    subjectLabel: str
    grade: str
    gradeLabel: str
    volume: str
    volumeLabel: str
    publisher: str
    edition: str
    units: list[TextbookUnitView]


class GenerationRequest(Model):
    schemaVersion: Literal["0.5.0"] = "0.5.0"
    idempotencyKey: Id
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12000)] = ""
    textbook: TextbookSelection | None = None
    pageCount: Annotated[int, Field(ge=MIN_PAGES, le=MAX_PAGES)] | None = None
    templateId: Id = "auto"
    materialIds: list[Id] = Field(default_factory=list, max_length=3)
    sourceMode: Literal["strict", "supplemented"] = "supplemented"
    acceptPartial: bool = False

    @model_validator(mode="after")
    def teaching_input(self):
        if self.textbook is None and len(self.prompt) < 8:
            raise ValueError("请选择教材单元，或提供至少 8 个字符的教学需求")
        return self


class PlannedObjective(Model):
    description: Nonempty
    assessment: Nonempty


class PlannedStage(Model):
    name: Nonempty
    activities: list[Nonempty] = Field(min_length=1, max_length=6)
    assessment: Nonempty


def answer_is_visible(answers: Sequence[str], visible: Sequence[str]) -> bool:
    """Shared existing answer-leak rule, used before and after content generation."""
    def normalized(value: str) -> str:
        return re.sub(r"[\W_]+", "", value.casefold())

    for answer in answers:
        key = normalized(answer)
        if any(key == normalized(line) or len(key) >= 8 and key in normalized(line) for line in visible):
            return True
    return False


class LearningVisual(Model):
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    query: Annotated[str, StringConstraints(max_length=120)] = ""
    assetKey: Id | None = Field(
        default=None,
        description="由服务端在本轮教材检索结果中绑定的资产 ID；上传资料图片使用 imageBlockId。",
    )
    imageBlockId: Id | None = None
    label: Annotated[str, StringConstraints(max_length=36)] = ""

    @model_validator(mode="after")
    def single_asset_source(self):
        if self.assetKey and self.imageBlockId:
            raise ValueError("每张图片只能选择 assetKey 或 imageBlockId 中的一种来源")
        return self


class InitialDisplayPlan(Model):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] = Field(description="首次显示的任务指令；字段名为 prompt，不是 task。")
    content: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=200)
    support: Annotated[str, StringConstraints(max_length=100)] = ""


class MediaIntent(Model):
    kind: Literal["image", "audio", "video"]
    slotId: Id
    objectId: Annotated[str, StringConstraints(pattern=r"^[0-9]+$")]
    sourceIndex: int = Field(ge=0, le=199)
    purpose: Nonempty


class PlannedMedia(MediaIntent):
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
    style: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    composition: Annotated[str, StringConstraints(max_length=500)] = ""
    targetDurationSeconds: int | None = Field(default=None, ge=1, le=360)
    audioMode: Literal["music", "song"] | None = None
    lyrics: Annotated[str, StringConstraints(max_length=3000)] = ""
    soundscape: Annotated[str, StringConstraints(max_length=500)] = ""
    music: Annotated[str, StringConstraints(max_length=500)] = ""

    @model_validator(mode="after")
    def media_content(self):
        if self.kind == "image":
            if self.targetDurationSeconds is not None or self.audioMode or self.lyrics or self.soundscape or self.music:
                raise ValueError("静态图片不设置音视频时长、歌词或声音参数")
        elif self.targetDurationSeconds is None:
            raise ValueError("音视频必须明确目标时长")
        if self.kind == "video":
            if not 4 <= self.targetDurationSeconds <= 15:
                raise ValueError("当前视频素材规划时长为 4–15 秒")
            if self.audioMode or self.lyrics:
                raise ValueError("视频使用 soundscape 和 music，不填写音乐生成模式或歌词")
        if self.kind == "audio":
            if re.search(r"\btts\b|语音合成|文本转语音|朗读录音|对白录音|\btext[- ]to[- ]speech\b", f"{self.purpose} {self.content}", re.I):
                raise ValueError("音乐生成不能承担 TTS、朗读或对白录音需求")
            if self.audioMode is None:
                raise ValueError("音频须明确为音乐或歌曲；当前没有 TTS 或对白生成能力")
            if self.audioMode == "song" and not self.lyrics.strip():
                raise ValueError("歌曲必须明确歌词")
            if self.audioMode == "music" and self.lyrics.strip():
                raise ValueError("纯音乐不安排人声歌词")
            if self.composition or self.soundscape or self.music:
                raise ValueError("音乐和歌曲使用 content/style/lyrics，不填写画面或视频声音参数")
        return self


class GeneratedMediaPlan(PlannedMedia):
    """Current model output contract; PlannedMedia also reads historical plans."""

    audioMode: Literal["song"] | None = Field(default=None, description="动态音频仅支持带人声和完整歌词的教学歌曲，使用 song；不规划纯音乐、无歌词伴奏、TTS、朗读或对白。图片和视频为 null。")
    lyrics: Annotated[str, StringConstraints(max_length=3000)] = Field(default="", description="音频必须提供实际演唱的完整教学歌词，不用占位歌词或纯音乐标记；图片和视频为空。")

    @model_validator(mode="after")
    def sung_content(self):
        if self.kind == "audio" and re.fullmatch(r"\[?(?:instrumental|no vocals|纯音乐|无歌词|纯伴奏)\]?", self.lyrics.strip(), re.I):
            raise ValueError("教学歌曲须提供实际演唱的歌词，不能使用纯音乐标记代替")
        return self


class PageTeachingPlan(Model):
    mainTask: Nonempty
    taskType: Literal["introduce", "observe", "demonstrate", "read-aloud", "explain", "practice", "discuss", "check", "summarize"]
    firstDisplay: InitialDisplayPlan
    answerReveal: bool = Field(description="teaching 的直接字段，与 firstDisplay 同级，不放入 firstDisplay。")
    answerPlan: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=200)
    contentKind: Literal["text", "table", "formula"] = "text"
    materials: list[LearningVisual] = Field(default_factory=list, max_length=20)
    media: list[PlannedMedia] = Field(default_factory=list, max_length=200)
    labelVisibility: Literal["initial", "answer"] = "initial"

    @model_validator(mode="after")
    def teaching_sequence(self):
        for keys in ([item.slotId for item in self.media], [item.objectId for item in self.media], [(item.kind, item.sourceIndex) for item in self.media]):
            if len(keys) != len(set(keys)):
                raise ValueError("每项媒体需求必须唯一对应模板区域、对象和来源索引")
        if any(visual.assetKey for visual in self.materials):
            raise ValueError("大纲不填写 assetKey，教学图片由服务端在固定来源中绑定")
        labels = [visual.label for visual in self.materials if visual.label]
        if self.taskType in DIRECT_DISPLAY_TASK_TYPES and self.answerReveal:
            raise ValueError("导入、示范、跟读、讲解、开放交流和总结直接展示内容，不设置答案揭示")
        if not self.answerReveal and (self.answerPlan or self.labelVisibility == "answer"):
            raise ValueError("不揭示答案的页面必须清空 answerPlan，图片标签首次显示")
        if self.answerReveal and not (self.answerPlan or labels and self.labelVisibility == "answer"):
            raise ValueError("答案揭示必须明确答案要点或待揭示的图片标签")
        if self.contentKind != "text" and self.materials:
            raise ValueError("表格、公式和图片活动分别成页")
        visible = [self.firstDisplay.prompt, *self.firstDisplay.content, self.firstDisplay.support]
        if self.labelVisibility == "initial":
            visible.extend(labels)
        revealed = self.answerPlan + (labels if self.labelVisibility == "answer" else [])
        if self.answerReveal and answer_is_visible(revealed, visible):
            raise ValueError("首次显示内容不能包含待揭示的完整答案，请明确示范或作答任务")
        return self

    @model_serializer(mode="wrap")
    def legacy_serialization(self, handler):
        result = handler(self)
        if not self.media:
            result.pop("media", None)
        return result


class OutlinePage(Model):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=56)]
    kind: Literal[
        "cover", "scene", "teaching", "examples", "dialogue", "practice", "assessment", "summary"
    ]
    stageIndex: int = Field(ge=0)
    summary: Nonempty
    studentAction: str = ""
    teaching: PageTeachingPlan | None = None
    activityType: Literal[
        "cover",
        "observe",
        "model",
        "guided-practice",
        "pair-practice",
        "check",
        "explain",
        "summary",
    ] = "explain"


class TeachingOutline(Model):
    title: Nonempty
    topic: Nonempty
    subject: Nonempty
    grade: Nonempty
    objectives: list[PlannedObjective] = Field(min_length=1, max_length=5)
    stages: list[PlannedStage] = Field(min_length=2, max_length=8)
    mediaStyle: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] | None = None
    pages: Sequence[OutlinePage] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)

    @model_validator(mode="after")
    def page_stages(self):
        if any(page.stageIndex >= len(self.stages) for page in self.pages):
            raise ValueError("页面对应的教学环节不存在")
        if self.pages[0].kind != "cover" or self.pages[-1].kind != "summary":
            raise ValueError("首尾页面应为封面与总结")
        return self

    @model_serializer(mode="wrap")
    def legacy_serialization(self, handler):
        result = handler(self)
        if self.mediaStyle is None:
            result.pop("mediaStyle", None)
        return result


class SourceQuote(Model):
    blockId: Id
    quote: Annotated[str, StringConstraints(min_length=1, max_length=300)]


class ClassroomPlannedPage(OutlinePage):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=48)]
    teaching: PageTeachingPlan
    studentAction: Nonempty
    activityType: Literal[
        "cover",
        "observe",
        "model",
        "guided-practice",
        "pair-practice",
        "check",
        "explain",
        "summary",
    ]

    @model_validator(mode="after")
    def consistent_presentation(self):
        if self.activityType in DIRECT_DISPLAY_ACTIVITIES and self.teaching.answerReveal:
            raise ValueError("封面、示范和总结不设置答案揭示")
        revealed = self.teaching.answerPlan + ([item.label for item in self.teaching.materials if item.label] if self.teaching.labelVisibility == "answer" else [])
        if self.teaching.answerReveal and answer_is_visible(revealed, [self.title]):
            raise ValueError("页面标题不能直接给出待揭示答案")
        if self.teaching.taskType not in ACTIVITY_TASK_TYPES[self.activityType]:
            raise ValueError("主要教学任务必须与活动类别一致，跟读或示范不能混成等待作答的任务")
        return self


class ClassroomOutline(TeachingOutline):
    pages: list[ClassroomPlannedPage] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)

    @model_validator(mode="after")
    def classroom_bookends(self):
        if self.pages[0].activityType != "cover" or self.pages[-1].activityType != "summary":
            raise ValueError("课堂首尾任务必须分别为主题导入和学习总结")
        return self



class LearningActivity(Model):
    kind: Literal[
        "cover",
        "observe",
        "model",
        "guided-practice",
        "pair-practice",
        "check",
        "explain",
        "summary",
    ]
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
    content: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    ] = Field(default_factory=list, max_length=200)
    responseFrame: Annotated[str, StringConstraints(max_length=100)] = ""
    answer: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    ] = Field(default_factory=list, max_length=200)
    materials: list[LearningVisual] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def classroom_capacity(self):
        if self.kind in {"cover", "model", "summary"} and self.answer:
            raise ValueError(
                "封面、示范和总结的目标语言放入 content；answer 专用于等待学生作答后的揭示"
            )
        return self


class ClassroomDraftPage(Model):
    heading: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=48)]
    activity: LearningActivity
    columns: list[Short] = Field(default_factory=list, max_length=4)
    rows: list[list[Short]] = Field(default_factory=list, max_length=5)
    formula: Annotated[str, StringConstraints(max_length=300)] = ""
    citations: list[SourceQuote] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def visual_content(self):
        if bool(self.columns) != bool(self.rows) or any(
            len(row) != len(self.columns) for row in self.rows
        ):
            raise ValueError("表格必须有完整一致的表头和数据")
        if sum(bool(value) for value in (self.columns, self.formula, self.activity.materials)) > 1:
            raise ValueError("表格、公式和图片活动分别成页")
        return self


class ClassroomDraft(Model):
    pages: list[ClassroomDraftPage] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)


class PlannedPageContent(Model):
    pageId: Id
    content: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=200)
    answer: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=200)
    columns: list[Short] = Field(default_factory=list, max_length=4)
    rows: list[list[Short]] = Field(default_factory=list, max_length=5)
    formula: Annotated[str, StringConstraints(max_length=300)] = ""
    citations: list[SourceQuote] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def structured_content(self):
        if bool(self.columns) != bool(self.rows) or any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("表格必须有完整一致的表头和数据")
        if self.columns and self.formula:
            raise ValueError("表格与公式分别成页")
        return self


class PlannedClassroomContent(Model):
    pages: list[PlannedPageContent] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)

    @model_validator(mode="after")
    def unique_pages(self):
        if len({page.pageId for page in self.pages}) != len(self.pages):
            raise ValueError("正文页面 ID 不能重复")
        return self


class MaterialIssue(Model):
    location: str
    message: str


class MaterialReport(Model):
    parserVersion: str
    blockCount: int
    textLength: int
    issues: list[MaterialIssue]


class MaterialBlock(Model):
    id: Id
    type: Literal["text", "table", "image"]
    text: str
    location: str
    rows: list[list[str]] | None = None
    bbox: list[float] | None = None
    assetId: str | None = None
    sha256: str | None = None
    mediaType: str | None = None


class MaterialView(Model):
    id: str
    filename: str
    status: str
    report: MaterialReport
    blocks: list[MaterialBlock]


class GenerationView(Model):
    id: str
    status: str
    stage: str
    attempt: int
    prompt: str
    request: GenerationRequest
    model: str
    plan: TeachingOutline | None
    planHash: str | None
    deckId: str | None
    errorCode: str | None
    report: dict | None


class ConfirmOutline(Model):
    planHash: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class RegenerateOutline(ConfirmOutline):
    idempotencyKey: Id


class ResumeGeneration(Model):
    idempotencyKey: Id
    planHash: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")] | None = None
