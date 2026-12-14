"""Small model-facing contracts; document geometry and identifiers stay server-owned."""

from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.schemas import Id, Model, Short, Text

Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class GenerationRequest(Model):
    idempotencyKey: Id
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=12000)]
    pageCount: int = Field(default=8, ge=4, le=20)
    durationMin: int = Field(default=40, ge=10, le=120)
    themeId: Literal["jade", "navy"] = "jade"
    templateId: Literal["auto", "teaching-basic", "english-studio"] = "auto"
    materialIds: list[Id] = Field(default_factory=list, max_length=3)
    sourceMode: Literal["strict", "supplemented"] = "supplemented"
    acceptPartial: bool = False


class PlannedObjective(Model):
    description: Nonempty
    assessment: Nonempty


class PlannedStage(Model):
    name: Nonempty
    durationMin: int = Field(ge=1, le=120)
    activities: list[Nonempty] = Field(min_length=1, max_length=6)
    assessment: Nonempty


class OutlinePage(Model):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=56)]
    kind: Literal[
        "cover", "scene", "teaching", "examples", "dialogue", "practice", "assessment", "summary"
    ]
    stageIndex: int = Field(ge=0)
    summary: Nonempty
    studentAction: str = ""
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


class ClassroomOutline(TeachingOutline):
    pages: list[ClassroomPlannedPage] = Field(min_length=4, max_length=20)

    @model_validator(mode="after")
    def classroom_bookends(self):
        if self.pages[0].activityType != "cover" or self.pages[-1].activityType != "summary":
            raise ValueError("课堂首尾任务必须分别为主题导入和学习总结")
        return self


class LearningVisual(Model):
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    query: Annotated[str, StringConstraints(max_length=120)] = ""
    assetKey: Id | None = Field(
        default=None,
        description="根据图意从 assetCatalog 选择的 key，与 subject 的文字写法无须相同；上传图用 imageBlockId。",
    )
    imageBlockId: Id | None = None
    label: Annotated[str, StringConstraints(max_length=36)] = ""

    @model_validator(mode="after")
    def single_asset_source(self):
        if self.assetKey and self.imageBlockId:
            raise ValueError("每张图片只能选择 assetKey 或 imageBlockId 中的一种来源")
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
