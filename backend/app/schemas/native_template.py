"""Native package contract. Visual properties remain in PresentationML."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_serializer, model_validator

from app.schemas.common import Id, Model

Sha256 = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
SourceField = Literal["heading", "task", "content", "support", "answer", "image", "imageLabel", "audio", "video"]
SUPPORTED_BINDING_VERSIONS = ("2.0.0", "2.1.0")


class NativeImageExample(Model):
    relationshipId: str
    part: str
    sha256: Sha256


class NativeExample(Model):
    text: str = ""
    paragraphs: list[str] = Field(default_factory=list)
    description: str = ""
    images: list[NativeImageExample] = Field(default_factory=list)


class NativeMediaReference(Model):
    element: str
    attribute: str


class NativeMediaResource(Model):
    relationshipId: str = Field(min_length=1)
    relationshipType: str = Field(min_length=1)
    part: str = Field(min_length=1)
    sha256: Sha256
    contentType: str = Field(min_length=1)
    sizeBytes: int = Field(gt=0)
    references: list[NativeMediaReference] = Field(min_length=1)


class NativeMediaObject(Model):
    objectId: str = Field(pattern=r"^[0-9]+$")
    kind: Literal["audio", "video"]
    resources: list[NativeMediaResource] = Field(min_length=1)
    poster: list[NativeImageExample] = Field(default_factory=list)
    frame: dict | None = None
    playback: list[dict] = Field(default_factory=list)
    actions: list[dict] = Field(default_factory=list)
    extensions: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_resources(self):
        ids = [resource.relationshipId for resource in self.resources]
        if len(ids) != len(set(ids)):
            raise ValueError("媒体资源的关系标识必须唯一")
        return self


class NativeMediaMetadata(Model):
    media: NativeMediaObject | None = None

    @model_serializer(mode="wrap")
    def serialize_media(self, handler):
        result = handler(self)
        # Historical blueprint hashes include the complete serialized prototype.
        # Do not add a null field to old objects or silently invalidate those hashes.
        if self.media is None:
            result.pop("media", None)
        return result


class NativeSource(Model):
    field: SourceField
    start: int = Field(default=0, ge=0, le=200)
    stop: int | None = Field(default=None, ge=1, le=201)

    @model_validator(mode="after")
    def ordered(self):
        if self.stop is not None and self.stop <= self.start:
            raise ValueError("来源切片终点必须大于起点")
        return self


class NativeTarget(Model):
    objectId: str = Field(pattern=r"^[0-9]+$")
    objectSha256: Sha256
    paragraph: int | None = Field(default=None, ge=0, le=1000)
    run: int | None = Field(default=None, ge=0, le=1000)
    # Inclusive, zero-based row/column bounds.
    cells: tuple[int, int, int, int] | None = None

    @model_validator(mode="after")
    def range_valid(self):
        if self.run is not None and self.paragraph is None:
            raise ValueError("文字片段必须指定段落")
        if self.cells is not None:
            r1, c1, r2, c2 = self.cells
            if min(self.cells) < 0 or r2 < r1 or c2 < c1 or max(self.cells) > 1000:
                raise ValueError("单元格范围不正确")
            if self.paragraph is not None:
                raise ValueError("单元格范围不能同时指定段落")
        return self


class NativeSlot(NativeMediaMetadata):
    id: Id
    name: Label
    kind: Literal["text", "image", "audio", "video"]
    purpose: Label
    semanticHint: str = ""
    example: NativeExample = Field(default_factory=NativeExample)
    readingOrder: int = Field(default=0, ge=0, le=999)
    animations: list[dict] = Field(default_factory=list)
    textCapacity: dict = Field(default_factory=dict)
    target: NativeTarget
    sources: list[NativeSource] = Field(min_length=1, max_length=7)
    required: bool = True
    minItems: int = Field(default=0, ge=0, le=20)
    maxItems: int = Field(default=3, ge=1, le=20)
    distribution: Literal["paragraphs", "join", "single", "cells"] = "paragraphs"
    separator: str = Field(default="\n", max_length=8)
    empty: Literal["clear", "reject"] = "clear"
    operation: Literal["replace-text", "replace-image", "fill-image", "replace-audio", "replace-video"] = "replace-text"
    inheritParagraph: int = Field(default=0, ge=0, le=1000)
    allowParagraphChange: bool = False
    allowFontResize: Literal[False] = False
    presentation: Literal["initial", "native-entrance", "answer-reveal"] = "initial"
    imageFit: Literal["contain", "cover"] = "contain"
    imageAspectRatio: float | None = Field(default=None, gt=0)
    imageTrim: bool = False
    labelSlotId: Id | None = None
    freezeAutoFit: bool = False

    @model_validator(mode="after")
    def consistent(self):
        if self.minItems > self.maxItems:
            raise ValueError("最少条数不能超过最多条数")
        if self.kind in {"audio", "video"}:
            if self.operation != f"replace-{self.kind}" or any(s.field != self.kind for s in self.sources):
                raise ValueError("音视频槽位只接受相同类型的来源及替换操作")
            if self.distribution != "single" or self.maxItems != 1 or self.target.paragraph is not None or self.target.run is not None or self.target.cells is not None:
                raise ValueError("每个原生音视频对象只能绑定一个完整媒体资源")
            if self.media is None or self.media.kind != self.kind or self.media.objectId != self.target.objectId:
                raise ValueError("音视频槽位须记录对应原生对象及嵌入式媒体")
            if self.allowParagraphChange or self.inheritParagraph or self.freezeAutoFit or self.labelSlotId or self.imageTrim:
                raise ValueError("音视频槽位不接受文字段落或图片编辑操作")
        elif self.kind == "image":
            if self.operation not in {"replace-image", "fill-image"} or any(s.field != "image" for s in self.sources):
                raise ValueError("图片槽位只支持图片来源及替换图片")
            if self.distribution != "single" or self.maxItems != 1 or self.target.paragraph is not None or self.target.cells is not None:
                raise ValueError("每个原生图片对象绑定一张图片")
            if self.allowParagraphChange or self.inheritParagraph != 0 or self.freezeAutoFit:
                raise ValueError("图片槽位不接受文字段落操作")
        elif self.operation != "replace-text" or any(s.field in {"image", "audio", "video"} for s in self.sources):
            raise ValueError("文字槽位只支持文字来源及替换文字")
        if self.kind not in {"audio", "video"} and self.media is not None:
            raise ValueError("图文槽位不能声明音视频资源")
        if (self.target.cells is not None) != (self.distribution == "cells"):
            raise ValueError("单元格填充必须指定范围和 cells 分配方式")
        if self.target.paragraph is not None and self.allowParagraphChange:
            raise ValueError("指定段落或文字片段时不能改变段落数量")
        if self.presentation == "answer-reveal" and any(s.field not in {"answer", "imageLabel", "image"} for s in self.sources):
            raise ValueError("答案揭示槽位不能隐藏首次展示正文")
        if any(s.field == "answer" for s in self.sources) and self.presentation != "answer-reveal":
            raise ValueError("答案必须绑定真实原生揭示动画")
        return self


class ObjectDisposition(NativeMediaMetadata):
    target: NativeTarget
    action: Literal["keep", "clear"]
    name: str = ""
    semanticHint: str = ""
    example: NativeExample = Field(default_factory=NativeExample)
    animations: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def media_identity(self):
        if self.media is not None and (self.media.objectId != self.target.objectId or self.action != "keep"):
            raise ValueError("固定媒体须保留对应的完整原生对象")
        return self


class NativePrototype(Model):
    id: Id
    name: Label
    slideId: str = Field(pattern=r"^[0-9]+$")
    pageNumber: int = Field(ge=1)
    role: Literal["cover", "body", "contents", "ending", "reference"] = "body"
    roleReason: str = ""
    transition: dict = Field(default_factory=dict)
    enabled: bool = False
    activities: list[Literal["cover", "observe", "model", "guided-practice", "pair-practice", "check", "explain", "summary"]] = Field(default_factory=list, max_length=8)
    slots: list[NativeSlot] = Field(default_factory=list, max_length=200)
    objects: list[ObjectDisposition] = Field(default_factory=list, max_length=1000)
    notes: Literal["clear", "keep"] = "clear"
    hiddenContent: Literal["clear", "keep"] = "clear"


class NativeBindings(Model):
    schemaVersion: Literal["2.0.0", "2.1.0"] = "2.0.0"
    namingConvention: Literal["semantic-object-names/1", "semantic-object-names/2"] = "semantic-object-names/1"
    templateId: Id
    name: Label
    description: str = Field(default="", max_length=2000)
    sourceFile: Literal["template.pptx"] = "template.pptx"
    sourceSha256: Sha256
    prototypes: list[NativePrototype] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_ids(self):
        expected_convention = "semantic-object-names/2" if self.schemaVersion == "2.1.0" else "semantic-object-names/1"
        if self.namingConvention != expected_convention:
            raise ValueError("对象命名规范与绑定协议版本不一致")
        if self.schemaVersion == "2.0.0" and any(rule.media is not None for page in self.prototypes for rule in [*page.slots, *page.objects]):
            raise ValueError("包含音视频资源的绑定须使用 2.1.0 协议")
        for items in ([p.id for p in self.prototypes], [p.slideId for p in self.prototypes]):
            if len(items) != len(set(items)):
                raise ValueError("原型 ID 和原生幻灯片标识必须唯一")
        for p in self.prototypes:
            ids = [s.id for s in p.slots]
            if len(ids) != len(set(ids)):
                raise ValueError("同一原型槽位 ID 必须唯一")
        return self


class NativeTemplateSummary(Model):
    id: str
    name: str
    description: str
    status: Literal["queued", "processing", "enabled", "failed", "cancelled"]
    stage: Literal["queued", "scanning", "binding", "rendering", "complete", "failed", "cancelled"]
    pageCount: int
    usablePageCount: int = 0
    generationReady: bool = True
    completedPages: int = 0
    previewReady: bool = False
    previewPage: int = Field(default=1, ge=1)
    error: str | None = None


class NativeDeck(Model):
    schemaVersion: Literal["native-pptx/1"] = "native-pptx/1"
    docId: Id
    revision: int = Field(ge=1)
    title: Label
    subject: str
    grade: str
    templateId: Id
    templateName: str
    pptxSha256: Sha256
    pageCount: int = Field(ge=1)
    semanticStatus: Literal["generated", "stale-after-edit"] = "generated"
    metadata: dict
    render: dict


class RestoreNativeRevision(Model):
    baseRevision: int = Field(ge=1)
    revision: int = Field(ge=1)
    idempotencyKey: Id


class NativeRuntimeConfig(Model):
    maxUploadBytes: None
    editor: Literal["browser-native"] = "browser-native"
    savePolicy: str = "网页编辑保存为新的不可变 PPTX 修订"
    renderer: str = "LibreOffice Impress"
    compatibility: str = "浏览器分步播放为近似呈现；目标 PowerPoint/WPS 效果需人工验收"
