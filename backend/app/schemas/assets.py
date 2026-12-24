"""Managed image references and native browser crop contracts."""

from typing import Literal

from pydantic import Field, model_serializer, model_validator

from app.schemas.common import Id, Model, Short
from app.schemas.generation import LearningVisual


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


class AssetRef(Model):
    id: Id
    sha256: str
    mediaType: str
    source: Short
    license: Short
    allowedUses: list[Literal["display", "export"]]


class ImageAssetView(Model):
    asset: AssetRef
    label: str


class PreparedVisual(Model):
    visual: LearningVisual
    asset: AssetRef
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    sourceIndex: int | None = Field(default=None, ge=0, le=19)

    @model_serializer(mode="wrap")
    def legacy_serialization(self, handler):
        result = handler(self)
        if self.sourceIndex is None:
            result.pop("sourceIndex", None)
        return result

    def reference(self) -> dict:
        result = self.asset.model_dump(mode="json")
        if self.width is not None and self.height is not None:
            result.update(width=self.width, height=self.height)
        return result


class PreparedMedia(Model):
    slotId: Id
    objectId: str = Field(pattern=r"^[0-9]+$")
    kind: Literal["audio", "video"]
    sourceIndex: int = Field(ge=0, le=199)
    asset: AssetRef
    sourceAsset: AssetRef | None = None
    durationSeconds: float = Field(gt=0, allow_inf_nan=False)
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)
    poster: AssetRef | None = None

    @model_validator(mode="after")
    def content_types(self):
        if not self.asset.mediaType.startswith(self.kind + "/") or self.kind == "video" and (not self.poster or not self.width or not self.height):
            raise ValueError("音视频素材须有匹配的类型，视频须记录真实帧尺寸与封面")
        if self.poster and self.poster.mediaType != "image/png":
            raise ValueError("视频封面必须是受管 PNG 图片")
        if self.sourceAsset and not self.sourceAsset.mediaType.startswith(self.kind + "/"):
            raise ValueError("媒体兼容副本须保留同类型的原始素材引用")
        return self


