"""Browser editing commands and a derived view of an immutable PPTX revision."""

from typing import Annotated, Literal
from pydantic import Field, model_validator
from app.schemas.common import Id, Model
from app.schemas.assets import Crop
from app.schemas.native_template import NativeDeck


class WebFrame(Model):
    x: float
    y: float
    w: float = Field(gt=0)
    h: float = Field(gt=0)


class WebObject(Model):
    id: Id
    kind: Literal["text", "image"]
    name: str
    frame: WebFrame
    text: str = ""
    style: dict = Field(default_factory=dict)
    imageUrl: str = ""
    imageWidth: int = 1
    imageHeight: int = 1
    crop: Crop = Field(default_factory=Crop)
    canEditText: bool = False
    canTransform: bool = True
    canDelete: bool = False
    entranceStep: int | None = None
    limitation: str = ""


class WebTransition(Model):
    effect: Literal["none", "cut", "fade", "push", "wipe", "cover", "uncover", "split"] = "none"
    sourceEffect: str = ""
    direction: Literal["left", "right", "up", "down"] = "left"
    orientation: Literal["horizontal", "vertical"] = "horizontal"
    outward: bool = False
    throughBlack: bool = False
    durationMs: int = Field(default=0, ge=0, le=10000)
    advanceOnClick: bool = True
    advanceAfterMs: int | None = Field(default=None, ge=0, le=2147483647)
    approximated: bool = False
    parameters: dict[str, str] = Field(default_factory=dict)


class WebPage(Model):
    id: Id
    title: str
    backgroundUrl: str
    objects: list[WebObject]
    transition: WebTransition = Field(default_factory=WebTransition)
    warnings: list[str] = Field(default_factory=list)


class WebPresentation(Model):
    deck: NativeDeck
    aspect: float = Field(gt=0)
    pages: list[WebPage]


class ObjectCommand(Model):
    pageId: Id
    objectId: Id


class WebText(ObjectCommand):
    op: Literal["text"]
    text: Annotated[str, Field(max_length=12000)]


class WebMove(ObjectCommand):
    op: Literal["frame"]
    frame: WebFrame


class WebImage(ObjectCommand):
    op: Literal["image"]
    assetId: Id


class WebCrop(ObjectCommand):
    op: Literal["crop"]
    crop: Crop


class WebDelete(ObjectCommand):
    op: Literal["delete"]


class WebInsert(ObjectCommand):
    op: Literal["insert"]
    kind: Literal["text", "image"]
    frame: WebFrame
    text: Annotated[str, Field(max_length=12000)] = ""
    assetId: Id | None = None

    @model_validator(mode="after")
    def image_source(self):
        if (self.kind == "image") != bool(self.assetId):
            raise ValueError("新增图片必须提供素材，新增文字不能携带图片素材")
        return self


WebOperation = Annotated[WebText | WebMove | WebImage | WebCrop | WebDelete | WebInsert, Field(discriminator="op")]


class WebSave(Model):
    baseRevision: int = Field(ge=1)
    idempotencyKey: Id
    operations: list[WebOperation] = Field(min_length=1, max_length=200)
