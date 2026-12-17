"""Internal page arrangements fixed before the content writer is called."""

from pydantic import Field

from app.schemas.common import Id, Model
from app.schemas.document import AssetRef
from app.schemas.generation import LearningVisual, PageTeachingPlan
from app.schemas.template import ResolvedSlot, SlotBinding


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


class BlueprintRegion(Model):
    binding: SlotBinding
    visual: ResolvedSlot
    unitsPerLine: float = Field(ge=0)
    lines: int = Field(ge=0)


class PageBlueprint(Model):
    pageId: Id
    pageIndex: int = Field(ge=0, le=19)
    title: str
    activityType: str
    teaching: PageTeachingPlan
    templateId: Id
    templateFingerprint: str
    layoutId: Id
    regions: dict[Id, BlueprintRegion]
    materials: list[PreparedVisual] = Field(default_factory=list, max_length=3)
