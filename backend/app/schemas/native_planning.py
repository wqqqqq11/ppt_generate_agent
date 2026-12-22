"""Server-owned template selection and native outline preflight contracts."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.schemas.common import Id, Model
from app.schemas.generation import LearningVisual, Nonempty, PageTeachingPlan, SourceQuote, TeachingOutline
from app.schemas.native_template import NativePrototype, Sha256, SourceField
from app.schemas.assets import PreparedVisual

PageTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=48)]


class NativePageIntent(Model):
    pageId: Id = Field(description="服务端给出的成品页标识，必须逐页原样复制。")
    title: PageTitle
    kind: Literal["cover", "scene", "teaching", "examples", "dialogue", "practice", "assessment", "summary"]
    stageIndex: int = Field(ge=0)
    summary: Nonempty
    studentAction: Nonempty
    activityType: Literal["cover", "observe", "model", "guided-practice", "pair-practice", "check", "explain", "summary"]
    mainTask: Nonempty
    knowledgePoints: list[Nonempty] = Field(min_length=1, max_length=5)


class NativePageChoice(NativePageIntent):
    templatePageId: Id


class NativeLessonPlan(TeachingOutline):
    # The server has already fixed the ordered page sequence.
    pages: list[NativePageIntent] = Field(min_length=4, max_length=20)

    @model_validator(mode="after")
    def classroom_bookends(self):
        if self.pages[0].activityType != "cover" or self.pages[-1].activityType != "summary":
            raise ValueError("课堂首尾任务必须分别为主题导入和学习总结")
        return self


class NativeLessonSelection(NativeLessonPlan):
    pages: list[NativePageChoice] = Field(min_length=4, max_length=20)


class NativePageTeaching(Model):
    pageId: Id
    title: PageTitle
    teaching: PageTeachingPlan


class NativeTeachingBatch(Model):
    pages: list[NativePageTeaching] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_pages(self):
        if len({page.pageId for page in self.pages}) != len(self.pages):
            raise ValueError("逐页教学安排的页面标识不能重复")
        return self


class NativeSequencePage(Model):
    pageId: Id
    pageIndex: int = Field(ge=0, le=19)
    templatePageId: Id
    sourceSlideId: str = Field(pattern=r"^[0-9]+$")
    sourcePageNumber: int = Field(ge=1)
    cycle: int = Field(ge=0)


class NativeRegionValues(Model):
    field: SourceField
    texts: list[Annotated[str, StringConstraints(max_length=100)]] = Field(default_factory=list)
    images: list[LearningVisual] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def field_type(self):
        if self.field == "image" and self.texts or self.field != "image" and self.images:
            raise ValueError("文字来源只能返回 texts，图片来源只能返回 images")
        return self


class NativeRegionRepair(Model):
    pageId: Id
    regionId: Id
    changes: list[NativeRegionValues] = Field(min_length=1, max_length=7)

    @model_validator(mode="after")
    def unique_fields(self):
        if len({change.field for change in self.changes}) != len(self.changes):
            raise ValueError("同一来源只能修改一次")
        return self


class NativePageEvidence(Model):
    pageId: Id
    citations: list[SourceQuote] = Field(default_factory=list, max_length=5)


class NativeEvidenceBatch(Model):
    pages: list[NativePageEvidence] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_pages(self):
        if len({page.pageId for page in self.pages}) != len(self.pages):
            raise ValueError("引用页面标识不能重复")
        return self


class NativeBlueprint(Model):
    pageId: Id
    pageIndex: int = Field(ge=0, le=19)
    title: str
    activityType: str
    teaching: PageTeachingPlan
    templateId: Id
    templateFingerprint: Sha256
    layoutId: Id
    prototype: NativePrototype
    regions: dict
    materials: list[PreparedVisual] = Field(default_factory=list, max_length=3)


class NativePageLayoutValidation(Model):
    pageId: Id
    blueprintHash: Sha256
    layoutPolicy: Literal["native-region-layout/1"] = "native-region-layout/1"
    render: dict


class NativeOutlinePreflight(Model):
    schemaVersion: Literal["native-outline/3"] = "native-outline/3"
    templateFingerprint: Sha256
    outlineHash: Sha256
    sequence: list[NativeSequencePage] = Field(min_length=4, max_length=20)
    pages: list[NativeBlueprint] = Field(min_length=4, max_length=20)
    layoutValidation: list[NativePageLayoutValidation] = Field(min_length=4, max_length=20)
    imageRetrieval: list[dict] = Field(default_factory=list)

    @model_validator(mode="after")
    def fixed_sequence(self):
        if len(self.sequence) != len(self.pages) or len(self.layoutValidation) != len(self.pages):
            raise ValueError("原生编排页数与固定模板序列不一致")
        for index, (assignment, page) in enumerate(zip(self.sequence, self.pages, strict=True)):
            if assignment.pageIndex != index or assignment.pageId != f"p{index + 1}" or page.pageId != assignment.pageId or page.pageIndex != index or page.layoutId != assignment.templatePageId or page.prototype.slideId != assignment.sourceSlideId:
                raise ValueError("原生编排改变了固定模板页序列")
            if self.layoutValidation[index].pageId != page.pageId:
                raise ValueError("原生渲染校验与编排页面不一致")
        return self
