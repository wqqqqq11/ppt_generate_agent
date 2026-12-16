"""Runtime contracts are authoritative; TypeScript is generated from OpenAPI."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Id = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]
Short = Annotated[str, StringConstraints(max_length=160)]
Text = Annotated[str, StringConstraints(max_length=12000)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class VersionRef(Model):
    id: Id
    version: str = "1.0.0"


class Frame(Model):
    x: float = Field(ge=0, le=1280)
    y: float = Field(ge=0, le=720)
    w: float = Field(gt=0, le=1280)
    h: float = Field(gt=0, le=720)


class Run(Model):
    text: Annotated[str, StringConstraints(max_length=4000)]
    bold: bool = False
    italic: bool = False
    underline: bool = False
    tone: Literal["default", "accent", "muted", "highlight", "success", "warning"] = "default"


class Block(Model):
    id: Id
    type: Literal["paragraph", "heading", "quote", "code"] = "paragraph"
    runs: list[Run] = Field(min_length=1, max_length=64)


class VisualOverride(Model):
    fontSizePt: float | None = Field(default=None, ge=18, le=72)
    align: Literal["left", "center", "right"] | None = None


class Crop(Model):
    x: float = Field(default=0, ge=0, lt=1)
    y: float = Field(default=0, ge=0, lt=1)
    w: float = Field(default=1, ge=0.01, le=1)
    h: float = Field(default=1, ge=0.01, le=1)

    @model_validator(mode="after")
    def bounds(self):
        if self.x + self.w > 1.000001 or self.y + self.h > 1.000001:
            raise ValueError("裁剪区域必须位于原图内")
        return self


class ElementBase(Model):
    id: Id
    slotId: Id | None = None
    role: Literal["title", "subtitle", "body", "caption", "image", "formula", "table", "decoration"]
    locked: bool = False
    origin: Literal["generated", "manual", "imported"] = "manual"
    lastEditedBy: Literal["user", "agent", "importer"] = "user"
    citationIds: list[Id] = []
    visibility: Literal["always", "question", "answer"] = "always"
    frameOverride: Frame | None = None
    visualOverride: VisualOverride | None = None
    aiProtectedFields: list[Literal["content", "geometry", "appearance", "asset", "crop"]] = Field(
        default_factory=list, max_length=5
    )

    @model_validator(mode="after")
    def editable_geometry(self):
        if self.slotId is None and self.frameOverride is None:
            raise ValueError("自由元素需要位置与尺寸")
        if self.visualOverride and self.visualOverride.fontSizePt is not None:
            minimum = 28 if self.role == "title" else 18 if self.role == "caption" else 20
            if self.visualOverride.fontSizePt < minimum:
                raise ValueError("字号低于该元素的可读性下限")
        return self


class TextElement(ElementBase):
    type: Literal["text"] = "text"
    blocks: list[Block] = Field(min_length=1, max_length=30)


class ImageElement(ElementBase):
    type: Literal["image"] = "image"
    assetId: Id
    purpose: Literal["decorative", "instructional"] = "instructional"
    alt: Short
    crop: Crop | None = None


class ShapeElement(ElementBase):
    type: Literal["shape"] = "shape"
    preset: Literal["rect", "line", "arrow"]
    label: Short = ""


class TableElement(ElementBase):
    type: Literal["table"] = "table"
    columns: list[Short] = Field(min_length=1, max_length=6)
    rows: list[list[Short]] = Field(max_length=12)

    @model_validator(mode="after")
    def rectangular(self):
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("表格每行的单元格数量必须与列数一致")
        return self


class FormulaElement(ElementBase):
    type: Literal["formula"] = "formula"
    latex: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    description: Short


Element = Annotated[
    TextElement | ImageElement | ShapeElement | TableElement | FormulaElement,
    Field(discriminator="type"),
]


class ClassroomPageInfo(Model):
    activity: Literal[
        "cover",
        "observe",
        "model",
        "guided-practice",
        "pair-practice",
        "check",
        "explain",
        "summary",
    ]
    studentAction: Short
    materialSubjects: list[Short] = []
    missingMaterials: list[Short] = []


class Page(Model):
    id: Id
    title: Short
    stageIds: list[Id] = []
    objectiveIds: list[Id] = []
    layoutId: Literal[
        "cover",
        "text",
        "image-text",
        "table",
        "formula",
        "english-cover",
        "english-objectives",
        "english-picture",
        "english-dialogue",
        "english-practice",
        "english-summary",
        "lesson-focus",
        "lesson-model",
        "lesson-board",
        "lesson-gallery",
    ]
    layoutVariant: Literal["default", "compact"] = "default"
    elements: list[Element] = Field(min_length=1, max_length=64)
    notes: Text = ""
    classroom: ClassroomPageInfo | None = None


class Canvas(Model):
    widthPx: Literal[1280] = 1280
    heightPx: Literal[720] = 720
    cssPxPerInch: Literal[96] = 96


class SourceSelection(Model):
    sourceId: Id
    version: str
    usage: Literal["evidence", "rewrite", "asset", "template"]
    includedBlockIds: list[Id] | None = None
    excludedBlockIds: list[Id] = []


class SourcePolicy(Model):
    mode: Literal["strict", "supplemented"] = "strict"
    sourceRefs: list[SourceSelection] = []
    knowledgeScopeRefs: list[VersionRef] = []
    assetLibraryRefs: list[VersionRef] = []

    @model_validator(mode="after")
    def strict_scope(self):
        if self.mode == "strict" and self.knowledgeScopeRefs:
            raise ValueError("严格模式禁止补充知识来源")
        return self


class TextbookRef(Model):
    publisher: Short
    edition: Short
    volume: Short


class DeckSpec(Model):
    topic: Short
    subject: Short
    grade: Short
    textbook: TextbookRef
    lessonKind: Literal["new", "review", "exercise", "other"] = "new"
    audience: Short
    themeRef: VersionRef
    layoutSetRef: VersionRef
    assumptions: list[Short] = []
    sourcePolicy: SourcePolicy

    @model_validator(mode="before")
    @classmethod
    def read_legacy_spec(cls, value):
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if key != "durationMin"}
        return value


class Objective(Model):
    id: Id
    description: Short
    assessment: Short


class Stage(Model):
    id: Id
    name: Short
    objectiveIds: list[Id]
    activities: list[Short]
    assessment: Short
    evidenceIds: list[Id] = []

    @model_validator(mode="before")
    @classmethod
    def read_legacy_stage(cls, value):
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if key != "durationMin"}
        return value


class LessonPlan(Model):
    id: Id
    revision: int = Field(ge=1)
    objectives: list[Objective]
    stages: list[Stage]


class PlannedPage(Model):
    id: Id
    title: Short
    stageIds: list[Id]
    objectiveIds: list[Id]
    summary: Short
    dependsOnPageIds: list[Id] = []


class ContentPlan(Model):
    id: Id
    pages: list[PlannedPage]


class AssetRef(Model):
    id: Id
    sha256: str
    mediaType: str
    source: Short
    license: Short
    allowedUses: list[Literal["display", "export"]]


class Evidence(Model):
    id: Id
    sourceId: Id
    sourceVersion: str
    title: Short
    excerpt: Text
    blockId: Id
    contentHash: str


class Citation(Model):
    id: Id
    claimId: Id
    elementId: Id
    blockId: Id | None = None
    evidenceId: Id
    quote: Text
    status: Literal["supported", "unsupported", "conflicting", "needs-review"]


class Doc(Model):
    schemaVersion: Literal["0.1.0", "0.2.0", "0.3.0"] = "0.3.0"
    docId: Id
    revision: int = Field(ge=1)
    title: Annotated[str, StringConstraints(min_length=1, max_length=160)]
    spec: DeckSpec
    lessonPlan: LessonPlan
    contentPlan: ContentPlan
    canvas: Canvas = Canvas()
    styleSetRef: VersionRef
    fontManifestRef: VersionRef
    pages: list[Page] = Field(min_length=1, max_length=40)
    evidence: list[Evidence] = []
    citations: list[Citation] = []
    assets: list[AssetRef] = []

    @model_validator(mode="before")
    @classmethod
    def read_legacy_document(cls, value):
        if isinstance(value, dict) and value.get("schemaVersion") in ("0.1.0", "0.2.0"):
            # Project old revisions into the current contract without rewriting saved JSON.
            return {**value, "schemaVersion": "0.3.0"}
        return value

    @model_validator(mode="after")
    def integrity(self):
        def unique(items, name):
            ids = [item.id for item in items]
            if len(ids) != len(set(ids)):
                raise ValueError(f"{name} ID 重复")
            return set(ids)

        page_ids = unique(self.pages, "页面")
        element_ids = unique([e for p in self.pages for e in p.elements], "元素")
        unique(
            [b for p in self.pages for e in p.elements if e.type == "text" for b in e.blocks],
            "段落",
        )
        objective_ids = unique(self.lessonPlan.objectives, "目标")
        stage_ids = unique(self.lessonPlan.stages, "环节")
        evidence_ids = unique(self.evidence, "证据")
        citation_ids = unique(self.citations, "引用")
        asset_ids = unique(self.assets, "素材")
        if [p.id for p in self.contentPlan.pages] != [p.id for p in self.pages]:
            raise ValueError("页面计划必须与文档顺序一致")
        for stage in self.lessonPlan.stages:
            if (
                not set(stage.objectiveIds) <= objective_ids
                or not set(stage.evidenceIds) <= evidence_ids
            ):
                raise ValueError("无效的环节引用")
        for page in self.pages:
            slots = [e.slotId for e in page.elements if e.slotId is not None]
            if len(set(slots)) != len(slots):
                raise ValueError("槽位重复")
            if not set(page.stageIds) <= stage_ids or not set(page.objectiveIds) <= objective_ids:
                raise ValueError("无效的教学引用")
            for element in page.elements:
                if not set(element.citationIds) <= citation_ids:
                    raise ValueError("无效的元素引用")
                if element.type == "image" and element.assetId not in asset_ids:
                    raise ValueError("素材不存在")
        for planned in self.contentPlan.pages:
            if not set(planned.dependsOnPageIds) <= page_ids:
                raise ValueError("页面依赖不存在")
        for citation in self.citations:
            if citation.elementId not in element_ids or citation.evidenceId not in evidence_ids:
                raise ValueError("引用关系不存在")
        return self


class ReplaceText(Model):
    op: Literal["replaceText"]
    elementId: Id
    blocks: list[Block] = Field(min_length=1, max_length=30)


class SetNotes(Model):
    op: Literal["setNotes"]
    pageId: Id
    notes: Text


class Rename(Model):
    op: Literal["renameDeck"]
    title: Annotated[str, StringConstraints(min_length=1, max_length=160)]


class ChangeTheme(Model):
    op: Literal["changeTheme"]
    themeId: Literal["jade", "navy"]


class Restore(Model):
    op: Literal["restoreRevision"]
    revision: int = Field(ge=1)


class SetFrame(Model):
    op: Literal["setFrameOverride"]
    elementId: Id
    frame: Frame | None


class SetVisual(Model):
    op: Literal["setVisualOverride"]
    elementId: Id
    visual: VisualOverride | None


class SetCrop(Model):
    op: Literal["setImageCrop"]
    elementId: Id
    crop: Crop | None


class SetProtection(Model):
    op: Literal["setElementProtection"]
    elementId: Id
    locked: bool


class InsertElement(Model):
    op: Literal["insertElement"]
    pageId: Id
    element: Element


class DeleteElement(Model):
    op: Literal["deleteElement"]
    elementId: Id


class ReorderElements(Model):
    op: Literal["reorderElements"]
    pageId: Id
    elementIds: list[Id] = Field(min_length=1, max_length=64)


class ReplaceImage(Model):
    op: Literal["replaceImage"]
    elementId: Id
    assetId: Id


class ImageAssetView(Model):
    asset: AssetRef
    label: str


Operation = Annotated[
    ReplaceText
    | SetNotes
    | Rename
    | ChangeTheme
    | Restore
    | SetFrame
    | SetVisual
    | SetCrop
    | SetProtection
    | InsertElement
    | DeleteElement
    | ReorderElements
    | ReplaceImage,
    Field(discriminator="op"),
]


class CommandRequest(Model):
    baseRevision: int = Field(ge=1)
    idempotencyKey: Id
    reason: Short
    operations: list[Operation] = Field(min_length=1, max_length=256)


class CreateDeck(Model):
    idempotencyKey: Id


class DeckSummary(Model):
    id: str
    title: str
    revision: int
    subject: str
    grade: str
    pageCount: int
    updatedAt: str


class HistoryEntry(Model):
    revision: int
    reason: str
    createdAt: str


class ExportRequest(Model):
    revision: int = Field(ge=1)
    idempotencyKey: Id
    acceptLossy: bool = False


class ExportView(Model):
    id: str
    deckId: str
    revision: int
    status: str
    attempt: int
    errorCode: str | None = None
    report: dict | None = None
