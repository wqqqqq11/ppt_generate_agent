"""Managed image references and native browser crop contracts."""

from typing import Literal

from pydantic import Field, model_validator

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

    def reference(self) -> dict:
        result = self.asset.model_dump(mode="json")
        if self.width is not None and self.height is not None:
            result.update(width=self.width, height=self.height)
        return result


