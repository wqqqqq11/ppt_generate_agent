"""Small model-facing contracts; document geometry and identifiers stay server-owned."""

import re

from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.schemas.common import Id, Model, Short, Text

Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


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
    schemaVersion: Literal["0.4.0"] = "0.4.0"
    idempotencyKey: Id
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12000)] = ""
    textbook: TextbookSelection | None = None
    pageCount: int = Field(default=8, ge=4, le=20)
    templateId: Id = "auto"
    materialIds: list[Id] = Field(default_factory=list, max_length=3)
    sourceMode: Literal["strict", "supplemented"] = "supplemented"
    acceptPartial: bool = False

    @model_validator(mode="before")
    @classmethod
    def read_legacy_request(cls, value):
        # Historical jobs retain their original JSON; retired fields never reach the model.
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if key != "durationMin"}
        return value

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

    @model_validator(mode="before")
    @classmethod
    def read_legacy_stage(cls, value):
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if key != "durationMin"}
        return value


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
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    content: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=3)
    support: Annotated[str, StringConstraints(max_length=100)] = ""


class PageTeachingPlan(Model):
    mainTask: Nonempty
    taskType: Literal["introduce", "observe", "demonstrate", "read-aloud", "explain", "practice", "discuss", "check", "summarize"]
    firstDisplay: InitialDisplayPlan
    answerReveal: bool
    answerPlan: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=2)
    contentKind: Literal["text", "table", "formula"] = "text"
    materials: list[LearningVisual] = Field(default_factory=list, max_length=3)
    labelVisibility: Literal["initial", "answer"] = "initial"

    @model_validator(mode="after")
    def teaching_sequence(self):
        if any(visual.assetKey for visual in self.materials):
            raise ValueError("大纲不填写 assetKey，教学图片由服务端在固定来源中绑定")
        labels = [visual.label for visual in self.materials if visual.label]
        if self.taskType in {"introduce", "demonstrate", "read-aloud", "explain", "discuss", "summarize"} and self.answerReveal:
            raise ValueError("导入、示范、跟读、讲解、开放交流和总结直接展示内容，不设置答案揭示")
        if not self.answerReveal and (self.answerPlan or self.labelVisibility == "answer"):
            raise ValueError("不揭示答案的页面必须清空 answerPlan，图片标签首次显示")
        if self.answerReveal and not (self.answerPlan or labels and self.labelVisibility == "answer"):
            raise ValueError("答案揭示必须明确答案要点或待揭示的图片标签")
        if self.contentKind != "text" and self.materials:
            raise ValueError("表格、公式和图片活动分别成页")
        if len(self.materials) > 1 and self.firstDisplay.content:
            raise ValueError("多图活动用任务、图片标签和支架组织，不附加 content")
        if self.answerPlan and len(self.firstDisplay.content) > 2:
            raise ValueError("需要答案揭示的页面最多保留两条学习提示")
        if len(self.materials) > 1 and len(self.answerPlan) > 1:
            raise ValueError("多图页面仅保留一句简短揭示答案")
        if len(self.materials) == 1 and labels and self.answerPlan:
            raise ValueError("单图已有完整揭示答案时，将图片 label 留空")
        visible = [self.firstDisplay.prompt, *self.firstDisplay.content, self.firstDisplay.support]
        if self.labelVisibility == "initial":
            visible.extend(labels)
        revealed = self.answerPlan + (labels if self.labelVisibility == "answer" else [])
        if self.answerReveal and answer_is_visible(revealed, visible):
            raise ValueError("首次显示内容不能包含待揭示的完整答案，请明确示范或作答任务")
        return self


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
    pages: Sequence[OutlinePage] = Field(min_length=4, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def read_legacy_outline(cls, value):
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if key != "lessonFocus"}
        return value

    @model_validator(mode="after")
    def page_stages(self):
        if any(page.stageIndex >= len(self.stages) for page in self.pages):
            raise ValueError("页面对应的教学环节不存在")
        if self.pages[0].kind != "cover" or self.pages[-1].kind != "summary":
            raise ValueError("首尾页面应为封面与总结")
        return self


class SourceQuote(Model):
    blockId: Id
    quote: Annotated[str, StringConstraints(min_length=1, max_length=300)]


class DraftPage(Model):
    heading: Annotated[str, StringConstraints(max_length=48)] = ""
    paragraphs: list[Annotated[str, StringConstraints(min_length=1, max_length=140)]] = Field(
        min_length=1, max_length=5
    )
    notes: Text
    columns: list[Short] = Field(default_factory=list, max_length=4)
    rows: list[list[Short]] = Field(default_factory=list, max_length=5)
    formula: Annotated[str, StringConstraints(max_length=300)] = ""
    imageBlockId: Id | None = None
    imageQuery: Annotated[str, StringConstraints(max_length=160)] = ""
    citations: list[SourceQuote] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def table_shape(self):
        if bool(self.columns) != bool(self.rows):
            raise ValueError("表头和数据行必须同时提供")
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("表格列数不一致")
        if sum(bool(value) for value in (self.columns, self.formula, self.imageBlockId)) > 1:
            raise ValueError("每页只能选择一种主要视觉元素")
        return self


class CourseDraft(Model):
    pages: list[DraftPage] = Field(min_length=4, max_length=20)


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
        if self.activityType in {"cover", "model", "summary"} and self.teaching.answerReveal:
            raise ValueError("封面、示范和总结不设置答案揭示")
        revealed = self.teaching.answerPlan + ([item.label for item in self.teaching.materials if item.label] if self.teaching.labelVisibility == "answer" else [])
        if self.teaching.answerReveal and answer_is_visible(revealed, [self.title]):
            raise ValueError("页面标题不能直接给出待揭示答案")
        allowed = {
            "cover": {"introduce"}, "observe": {"observe", "read-aloud"},
            "model": {"demonstrate", "read-aloud"}, "explain": {"explain", "demonstrate"},
            "guided-practice": {"practice"}, "pair-practice": {"practice", "discuss"},
            "check": {"check"}, "summary": {"summarize"},
        }
        if self.teaching.taskType not in allowed[self.activityType]:
            raise ValueError("主要教学任务必须与活动类别一致，跟读或示范不能混成等待作答的任务")
        return self


class ClassroomOutline(TeachingOutline):
    pages: list[ClassroomPlannedPage] = Field(min_length=4, max_length=20)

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
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    content: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    ] = Field(default_factory=list, max_length=3)
    responseFrame: Annotated[str, StringConstraints(max_length=100)] = ""
    answer: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    ] = Field(default_factory=list, max_length=2)
    materials: list[LearningVisual] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def classroom_capacity(self):
        if len(self.materials) > 1 and self.content:
            raise ValueError(
                "多图活动用 prompt 说明任务、responseFrame 提供支架，不再附加大段 content"
            )
        if self.kind in {"cover", "model", "summary"} and self.answer:
            raise ValueError(
                "封面、示范和总结的目标语言放入 content；answer 专用于等待学生作答后的揭示"
            )
        if self.answer and len(self.content) > 2:
            raise ValueError("需要答案揭示的页面最多保留两条学习提示")
        if len(self.materials) > 1 and len(self.answer) > 1:
            raise ValueError("多图页面仅保留一句简短揭示答案")
        if len(self.materials) == 1 and self.materials[0].label and self.answer:
            raise ValueError("单图任务已有完整揭示答案时，将图片 label 留空，避免重复呈现")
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
    pages: list[ClassroomDraftPage] = Field(min_length=4, max_length=20)


class PlannedPageContent(Model):
    pageId: Id
    content: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=3)
    answer: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=2)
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
    pages: list[PlannedPageContent] = Field(min_length=4, max_length=20)

    @model_validator(mode="after")
    def unique_pages(self):
        if len({page.pageId for page in self.pages}) != len(self.pages):
            raise ValueError("正文页面 ID 不能重复")
        return self


class PlannedContentBatch(PlannedClassroomContent):
    """One writer request; the assembled whole lesson still requires 4–20 pages."""
    pages: list[PlannedPageContent] = Field(min_length=1, max_length=20)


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
