"""Unversioned, self-contained template packages. No cross-package inheritance."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.schemas.common import Canvas, Frame, Id, Model, Short

Color = Annotated[str, StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$")]
Token = Annotated[str, StringConstraints(pattern=r"^\{(?:palette|scale|space)\.[A-Za-z0-9_-]+\}$")]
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
    fontFamily: Literal["Noto Sans SC"]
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


class TemplateStyle(Model):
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


class TemplateSlot(Model):
    style: Id
    frame: Frame
    align: Literal["left", "center", "right"] = "left"


class ResolvedSlot(Model):
    frame: Frame
    fontSizePt: float = Field(ge=8, le=96)
    lineHeight: float = Field(ge=1, le=2)
    paragraphAfterPx: float = Field(default=0, ge=0, le=1280)
    cellPaddingPx: float | None = Field(default=None, ge=0, le=64)
    align: Literal["left", "center", "right"] = "left"


class ShapeDecoration(Model):
    kind: Literal["shape"]
    id: Id
    preset: Literal["rect", "roundRect", "ellipse"]
    frame: Frame
    fill: Color | Token
    radiusPx: float = Field(default=0, ge=0, le=720)


class ImageDecoration(Model):
    kind: Literal["image"]
    id: Id
    frame: Frame
    assetId: Id
    fit: Literal["contain", "cover"] = "contain"


class TextDecoration(Model):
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

    @model_validator(mode="after")
    def unique_decorations(self):
        if len({d.id for d in self.decorations}) != len(self.decorations):
            raise ValueError("同一版式的装饰 ID 不能重复")
        return self


class LayoutRoles(Model):
    cover: Id
    text: Id
    imageText: Id
    table: Id
    formula: Id
    focus: Id
    model: Id
    board: Id
    gallery: Id


class TemplateLayouts(Model):
    roles: LayoutRoles
    layouts: dict[Id, TemplateLayout] = Field(min_length=1, max_length=64)


class AnimationPreset(Model):
    """The executable scope is two-state click reveal, not native PPT animation."""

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
