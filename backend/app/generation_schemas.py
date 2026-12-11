"""Small model-facing contracts; document geometry and identifiers stay server-owned."""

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


class TeachingOutline(Model):
    title: Nonempty
    topic: Nonempty
    subject: Nonempty
    grade: Nonempty
    objectives: list[PlannedObjective] = Field(min_length=1, max_length=5)
    stages: list[PlannedStage] = Field(min_length=2, max_length=8)
    pages: list[OutlinePage] = Field(min_length=4, max_length=20)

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
