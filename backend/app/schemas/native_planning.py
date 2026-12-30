"""Server-owned template selection and native outline preflight contracts."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_serializer, model_validator

from app.schemas.common import Id, Model
from app.schemas.generation import MAX_PAGES, MIN_PAGES, GeneratedMediaPlan, LearningVisual, MediaIntent, Nonempty, PageTeachingPlan, PlannedMedia, SourceQuote, TeachingOutline
from app.schemas.native_template import NativePrototype, Sha256, SourceField
from app.schemas.assets import PreparedMedia, PreparedVisual
from app.schemas.rich_text import NativeTextFormatting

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
    mediaUses: list[MediaIntent] = Field(default_factory=list, max_length=200)


class NativePageChoice(NativePageIntent):
    templatePageId: Id


class NativeLessonPlan(TeachingOutline):
    # The server has already fixed the ordered page sequence.
    pages: list[NativePageIntent] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)

    @model_validator(mode="after")
    def classroom_bookends(self):
        if self.pages[0].activityType != "cover" or self.pages[-1].activityType != "summary":
            raise ValueError("课堂首尾任务必须分别为主题导入和学习总结")
        return self


class NativeLessonSelection(NativeLessonPlan):
    pages: list[NativePageChoice] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)


class NativePageTeaching(Model):
    pageId: Id
    title: PageTitle
    teaching: PageTeachingPlan
    textFormatting: list[NativeTextFormatting] = Field(default_factory=list, max_length=200)

    @model_validator(mode="before")
    @classmethod
    def canonical_display_fields(cls, value):
        """Normalize only known, lossless spelling/location mistakes."""
        if not isinstance(value, dict) or not isinstance(value.get("teaching"), dict):
            return value
        data = dict(value)
        teaching = dict(data["teaching"])
        display = teaching.get("firstDisplay")
        if not isinstance(display, dict):
            return value
        display = dict(display)
        if "task" in display and ("prompt" not in display or display["prompt"] == display["task"]):
            display["prompt"] = display.pop("task")
        if "answerReveal" in display and ("answerReveal" not in teaching or teaching["answerReveal"] == display["answerReveal"]):
            teaching["answerReveal"] = display.pop("answerReveal")
        teaching["firstDisplay"] = display
        data["teaching"] = teaching
        return data

    @model_validator(mode="after")
    def unique_formatting(self):
        if len({item.slotId for item in self.textFormatting}) != len(self.textFormatting):
            raise ValueError("同一原生区域只能配置一次文字格式分配")
        return self


class GeneratedPageTeachingPlan(PageTeachingPlan):
    media: list[GeneratedMediaPlan] = Field(default_factory=list, max_length=200)


class NativePageTeachingDraft(NativePageTeaching):
    teaching: GeneratedPageTeachingPlan


class NativeTeachingBatch(Model):
    pages: list[NativePageTeaching] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_pages(self):
        if len({page.pageId for page in self.pages}) != len(self.pages):
            raise ValueError("逐页教学安排的页面标识不能重复")
        return self


class NativeSequencePage(Model):
    pageId: Id
    pageIndex: int = Field(ge=0, le=MAX_PAGES - 1)
    templatePageId: Id
    sourceSlideId: str = Field(pattern=r"^[0-9]+$")
    sourcePageNumber: int = Field(ge=1)
    cycle: int = Field(ge=0)


class NativeRegionValues(Model):
    field: SourceField
    texts: list[Annotated[str, StringConstraints(max_length=100)]] = Field(default_factory=list, max_length=200, description="只返回出错区域内此来源的新文字，不返回整页数组或空字符串占位。")
    images: list[LearningVisual] = Field(default_factory=list, max_length=20, description="只返回出错区域对应的图片，不返回其他区域的图片。")
    media: list[GeneratedMediaPlan] = Field(default_factory=list, max_length=1, description="只返回当前图片、音频或视频区域的素材需求；保持原区域、对象、来源索引和教学用途。新音频仅选择自然朗读或角色对白，不生成纯音乐或歌曲。")

    @model_validator(mode="after")
    def field_type(self):
        if self.field in {"image", "audio", "video"}:
            if self.texts or self.field != "image" and self.images or any(item.kind != self.field for item in self.media):
                raise ValueError("媒体来源只返回对应类型的素材需求；图片可同时返回 images")
        elif self.images or self.media:
            raise ValueError("文字来源只能返回 texts")
        return self


class NativeRegionRepair(Model):
    pageId: Id
    regionId: Id
    changes: list[NativeRegionValues] = Field(default_factory=list, max_length=7)
    textFormatting: NativeTextFormatting | None = None

    @model_validator(mode="after")
    def unique_fields(self):
        if not self.changes and self.textFormatting is None:
            raise ValueError("局部修复须修改文字来源或格式分配")
        if len({change.field for change in self.changes}) != len(self.changes):
            raise ValueError("同一来源只能修改一次")
        return self


class NativePageRegionRepair(Model):
    pageId: Id
    patches: list[NativeRegionRepair] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_regions(self):
        if any(patch.pageId != self.pageId for patch in self.patches):
            raise ValueError("同一轮区域修复只能修改当前页")
        if len({patch.regionId for patch in self.patches}) != len(self.patches):
            raise ValueError("同一区域只能提交一次补丁")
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
    pageIndex: int = Field(ge=0, le=MAX_PAGES - 1)
    title: str
    activityType: str
    teaching: PageTeachingPlan
    templateId: Id
    templateFingerprint: Sha256
    layoutId: Id
    prototype: NativePrototype
    regions: dict
    materials: list[PreparedVisual] = Field(default_factory=list, max_length=20)
    mediaAssets: list[PreparedMedia] = Field(default_factory=list, max_length=200)
    mediaPlanning: bool = False
    pendingMedia: list[PlannedMedia] = Field(default_factory=list, max_length=200)

    @model_serializer(mode="wrap")
    def legacy_serialization(self, handler):
        result = handler(self)
        if not self.mediaPlanning:
            result.pop("mediaPlanning", None)
        if not self.pendingMedia:
            result.pop("pendingMedia", None)
        if not self.mediaAssets:
            result.pop("mediaAssets", None)
        return result


class NativePageLayoutValidation(Model):
    pageId: Id
    blueprintHash: Sha256
    layoutPolicy: Literal["native-region-layout/1"] = "native-region-layout/1"
    render: dict


class NativeOutlinePreflight(Model):
    schemaVersion: Literal["native-outline/3", "native-outline/4"] = "native-outline/3"
    templateFingerprint: Sha256
    outlineHash: Sha256
    sequence: list[NativeSequencePage] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)
    pages: list[NativeBlueprint] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)
    layoutValidation: list[NativePageLayoutValidation] = Field(min_length=MIN_PAGES, max_length=MAX_PAGES)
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
