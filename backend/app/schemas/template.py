"""Unversioned, self-contained template packages. No cross-package inheritance."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.schemas.common import Canvas, Frame, Id, Model, Short
from app.schemas.presentation import PresentationEffect
from app.schemas.visual import Color, FontName, ObjectVisual, Token

Size = Annotated[float, Field(ge=0, le=1280)]
Visibility = Literal["always", "question", "answer"]


class TemplateRegistry(Model):
    defaultTemplateId: Id
    templates: list[Id] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def registered_default(self):
        if len(set(self.templates)) != len(self.templates):
            raise ValueError("模板 ID 不能重复")
        if self.defaultTemplateId not in self.templates:
            raise ValueError("默认模板未登记")
        return self


class TemplateFiles(Model):
    theme: Literal["theme.json"]
    styles: Literal["styles.json"]
    tone: Literal["tone.json"]
    layouts: Literal["layouts.json"]
    animations: Literal["animations.json"]
    bindings: Literal["bindings.json"]


class TemplateAsset(Model):
    id: Id
    path: Annotated[str, StringConstraints(pattern=r"^assets/[A-Za-z0-9_./-]+$")]
    sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    mediaType: Literal["image/png", "image/jpeg", "image/webp"]
    alt: Short


class TemplateManifest(Model):
    id: Id
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    description: Short
    canvas: Canvas
    files: TemplateFiles
    assets: list[TemplateAsset] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def unique_assets(self):
        if self.id == "auto":
            raise ValueError("auto 是默认选择指令，不能用作模板 ID")
        if len({a.id for a in self.assets}) != len(self.assets):
            raise ValueError("模板素材 ID 不能重复")
        return self


class TemplateTheme(Model):
    fontFamily: FontName
    palette: dict[Id, Color]
    scale: dict[Id, Annotated[float, Field(ge=8, le=96)]]
    space: dict[Id, Annotated[float, Field(ge=0, le=128)]]

    @model_validator(mode="after")
    def required_palette(self):
        required = {
            "background",
            "text",
            "accent",
            "muted",
            "surface",
            "highlight",
            "warning",
            "tableHeaderText",
            "tableStripe",
            "tableBorder",
        }
        if missing := required - self.palette.keys():
            raise ValueError(f"缺少主题颜色：{', '.join(sorted(missing))}")
        return self


class TemplateStyle(ObjectVisual):
    extends: Id | None = None
    fontSizePt: Annotated[float, Field(ge=8, le=96)] | Token | None = None
    lineHeight: Annotated[float, Field(ge=1, le=2)] | None = None
    paragraphAfterPx: Size | Token | None = None
    cellPaddingPx: Annotated[float, Field(ge=0, le=64)] | Token | None = None


class TemplateStyles(Model):
    styles: dict[Id, TemplateStyle] = Field(min_length=1, max_length=128)
    compactStyles: dict[Id, TemplateStyle]
    freeElementStyle: Id
    classroomMinimumFontSizePt: float = Field(ge=20, le=40)


class TemplateTone(Model):
    color: Color | Token
    backgroundColor: Color | Token | None = None


class TemplateSlot(ObjectVisual):
    style: Id
    frame: Frame
    align: Literal["left", "center", "right"] = "left"
    purpose: Annotated[str, StringConstraints(max_length=1000)] = ""


class ResolvedStyle(ObjectVisual):
    fontSizePt: float = Field(ge=8, le=96)
    lineHeight: float = Field(ge=1, le=2)
    paragraphAfterPx: float = Field(default=0, ge=0, le=1280)
    cellPaddingPx: float | None = Field(default=None, ge=0, le=64)
    align: Literal["left", "center", "right"] = "left"


class ResolvedSlot(ResolvedStyle):
    frame: Frame
    purpose: str = ""


class ShapeDecoration(ObjectVisual):
    kind: Literal["shape"]
    id: Id
    preset: Literal["rect", "roundRect", "ellipse"]
    frame: Frame
    fill: Color | Token | None = None
    radiusPx: float = Field(default=0, ge=0, le=720)
    stroke: Color | Token | None = None
    strokeWidthPx: float = Field(default=0, ge=0, le=32)
    strokeDash: Literal["solid", "dash", "dot"] = "solid"


class ImageDecoration(ObjectVisual):
    kind: Literal["image"]
    id: Id
    frame: Frame
    assetId: Id
    fit: Literal["contain", "cover"] = "contain"


class TextDecoration(ObjectVisual):
    kind: Literal["text"]
    id: Id
    frame: Frame
    style: Id
    color: Color | Token
    content: Literal["subject-grade", "page-number", "literal"]
    text: Short = ""
    align: Literal["left", "center", "right"] = "left"


Decoration = Annotated[
    ShapeDecoration | ImageDecoration | TextDecoration, Field(discriminator="kind")
]


class TemplateLayout(Model):
    name: Short
    slots: dict[Id, TemplateSlot] = Field(min_length=1, max_length=64)
    decorations: list[Decoration] = Field(default_factory=list, max_length=64)
    animationPreset: Id
    entrances: list["EntranceBinding"] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def unique_decorations(self):
        if len({d.id for d in self.decorations}) != len(self.decorations):
            raise ValueError("同一版式的装饰 ID 不能重复")
        return self


class TemplateLayouts(Model):
    roles: dict[Id, Id]
    layouts: dict[Id, TemplateLayout] = Field(min_length=1, max_length=64)


class AnimationPreset(Model):
    """Two-state answer reveal; object entrance effects are declared separately."""

    initialVisibility: list[Visibility] = Field(min_length=1, max_length=3)
    revealedVisibility: list[Visibility] = Field(min_length=1, max_length=3)
    trigger: Literal["click"]
    effect: Literal["instant"]
    durationMs: Literal[0]
    delayMs: Literal[0]
    pptxMode: Literal["expanded-slides"]

    @model_validator(mode="after")
    def reveal_states(self):
        if set(self.initialVisibility) != {"always", "question"}:
            raise ValueError("初始状态必须显示常驻内容和问题，答案保持隐藏")
        if set(self.revealedVisibility) != {"always", "answer"}:
            raise ValueError("揭示状态必须显示常驻内容和答案")
        if len(set(self.initialVisibility)) != len(self.initialVisibility) or len(
            set(self.revealedVisibility)
        ) != len(self.revealedVisibility):
            raise ValueError("显示状态不能重复")
        return self


class TemplateAnimations(Model):
    presets: dict[Id, AnimationPreset] = Field(min_length=1, max_length=32)
    entrances: dict[Id, "EntranceEffect"] = Field(default_factory=dict, max_length=64)


class EntranceEffect(Model):
    presetClass: Literal["entr"]
    presetID: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,4}$")]
    presetSubtype: Annotated[str, StringConstraints(pattern=r"^[0-9]{1,4}$")]
    trigger: Literal["click"]
    durationMs: int = Field(ge=1, le=30000)
    delayMs: int = Field(ge=0, le=30000)
    filter: Literal["fade", "circle(in)", "randombar(horizontal)"]
    motion: Literal["none", "float-up", "zoom"]
    motionFraction: float = Field(default=0, ge=0, le=1)
    webPlayback: Literal["css", "instant"]
    pptxPlayback: Literal["native"]
    behavior: Annotated[str, StringConstraints(max_length=1000)] = ""


class EntranceBinding(Model):
    target: Annotated[str, StringConstraints(pattern=r"^(slot|decoration):[A-Za-z0-9_-]{1,80}$")]
    effect: Id
    order: int = Field(ge=1, le=128)


SemanticField = Literal[
    "heading", "task", "content", "support", "answer", "image", "imageLabel", "table", "formula"
]


class BindingSource(Model):
    field: SemanticField
    start: int = Field(default=0, ge=0, le=32)
    stop: int | None = Field(default=None, ge=1, le=33)

    @model_validator(mode="after")
    def valid_slice(self):
        if self.stop is not None and self.stop <= self.start:
            raise ValueError("内容绑定的 stop 必须大于 start")
        if self.field in {"heading", "task", "support", "table", "formula"} and (
            self.start or self.stop is not None
        ):
            raise ValueError("标量内容不允许使用列表切片")
        return self


class SlotBinding(Model):
    required: bool = False
    kind: Literal["text", "image", "table", "formula"]
    sources: list[BindingSource] = Field(min_length=1, max_length=12)
    role: Literal["title", "subtitle", "body", "caption", "image", "table", "formula"]
    visibility: Literal["auto", "always", "question", "answer"] = "auto"
    questionWhenAnswers: bool = False
    maxItems: int = Field(default=12, ge=1, le=32)

    @model_validator(mode="after")
    def source_types(self):
        allowed = {
            "text": {"heading", "task", "content", "support", "answer", "imageLabel"},
            "image": {"image"},
            "table": {"table"},
            "formula": {"formula"},
        }
        if not {s.field for s in self.sources} <= allowed[self.kind]:
            raise ValueError("槽位类型与内容来源不匹配")
        if self.kind != "text" and len(self.sources) != 1:
            raise ValueError("非文字绑定只允许一个内容来源")
        if any(s.field == "answer" for s in self.sources) and (
            len(self.sources) != 1 or self.visibility not in {"auto", "answer"}
        ):
            raise ValueError("答案只能绑定到独立的揭示区域")
        fields = {source.field for source in self.sources}
        if "imageLabel" in fields and len(fields) > 1 and self.visibility == "auto":
            raise ValueError("自动揭示的图片标签不能与任务正文混入同一个区域")
        if "answer" in fields and self.questionWhenAnswers:
            raise ValueError("答案区域不能标记为待作答时显示")
        if (self.kind == "text") != (self.role in {"title", "subtitle", "body", "caption"}):
            raise ValueError("槽位类型与元素角色不匹配")
        return self


class LayoutBinding(Model):
    activities: list[Id] = Field(default_factory=list, max_length=32)
    priority: int = Field(default=0, ge=-1000, le=1000)
    minImages: int = Field(default=0, ge=0, le=32)
    maxImages: int = Field(default=0, ge=0, le=32)
    minContentItems: int = Field(default=0, ge=0, le=32)
    slots: dict[Id, SlotBinding] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def image_range(self):
        if self.minImages > self.maxImages:
            raise ValueError("图片数量范围无效")
        return self


class TemplateBindings(Model):
    layouts: dict[Id, LayoutBinding] = Field(min_length=1, max_length=64)


TemplateLayout.model_rebuild()
TemplateAnimations.model_rebuild()


class ResolvedTextDecoration(ResolvedStyle):
    kind: Literal["text"]
    id: Id
    frame: Frame
    color: Color
    content: Literal["subject-grade", "page-number", "literal"]
    text: Short = ""


ResolvedDecoration = Annotated[
    ShapeDecoration | ImageDecoration | ResolvedTextDecoration, Field(discriminator="kind")
]


class TemplateSummary(Model):
    id: Id
    name: str
    description: str


class ManagedTemplateAsset(Model):
    id: Id
    sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    mediaType: Literal["image/png", "image/jpeg", "image/webp"]
    alt: Short
    url: str


class LayoutCapability(Model):
    layoutId: Id
    boundSlots: int
    unboundSlots: list[Id]
    entrances: int


class EffectCapability(Model):
    id: Id
    web: Literal["exact", "approximate"]
    pptx: Literal["native"]


class TemplateCapabilities(Model):
    status: Literal["supported"]
    layouts: list[LayoutCapability]
    effects: list[EffectCapability]
    answerRevealPptx: Literal["expanded-slides"]
    limits: list[str]


class TemplateCatalog(Model):
    id: Id
    name: str
    description: str
    defaultTemplateId: Id
    templates: list[TemplateSummary]
    canvas: Canvas
    fontFamily: FontName
    palette: dict[Id, Color]
    layouts: dict[Id, dict[Id, ResolvedSlot]]
    decorations: dict[Id, list[ResolvedDecoration]]
    tones: dict[Id, TemplateTone]
    compactStyles: dict[Id, ResolvedStyle]
    freeElementStyle: ResolvedStyle
    classroomMinimumFontSizePt: float
    layoutRoles: dict[Id, Id]
    bindings: dict[Id, LayoutBinding]
    layoutEntrances: dict[Id, list[EntranceBinding]]
    layoutAnimations: dict[Id, Id]
    animations: TemplateAnimations
    entranceEffects: dict[Id, PresentationEffect]
    capabilities: TemplateCapabilities
    assets: dict[Id, ManagedTemplateAsset]
    engineVersion: str
    fingerprint: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
