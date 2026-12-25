"""Model-facing semantic choices; native identities and formatting stay server-owned."""

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.common import Model
from app.schemas.native_template import Label, SourceField


class ObjectSemantics(Model):
    objectIndex: int = Field(ge=0, le=999)
    sources: list[SourceField] = Field(default_factory=list, max_length=7)
    labelObjectIndex: int | None = Field(default=None, ge=0, le=999)
    readingOrder: int = Field(default=0, ge=0, le=999)
    imageFit: Literal["contain", "cover"] = "contain"
    revealLabel: bool = False

    @model_validator(mode="after")
    def semantic_choice(self):
        if len(self.sources) != len(set(self.sources)):
            raise ValueError("同一对象不能重复声明同一来源")
        if self.revealLabel and self.sources != ["imageLabel"]:
            raise ValueError("revealLabel 只用于明确作为答案揭示的图片说明")
        return self


class RecognizedObject(ObjectSemantics):
    """Complete checkpoint record; deterministic fields are filled by the server."""

    usage: Literal["dynamic", "fixed"]
    paragraph: int | None = Field(default=None, ge=0, le=1000)
    run: int | None = Field(default=None, ge=0, le=1000)

    @model_validator(mode="after")
    def complete_choice(self):
        if (self.usage == "dynamic") != bool(self.sources):
            raise ValueError("动态对象必须选择内容来源，固定对象不能声明来源")
        if self.run is not None and self.paragraph is None:
            raise ValueError("文字片段必须属于一个真实段落")
        if self.usage != "dynamic" and (self.paragraph is not None or self.run is not None or self.labelObjectIndex is not None):
            raise ValueError("固定和清理对象不接受局部填充配置")
        return self


class PageSemantics(Model):
    name: Label
    reason: str = Field(min_length=1, max_length=1000)
    inheritedContentSafe: bool = True


class RecognizedPage(PageSemantics):
    objects: list[RecognizedObject] = Field(max_length=1000)


class PageRecognitionChoices(PageSemantics):
    objects: list[ObjectSemantics] = Field(max_length=1000)


class ObjectRecognitionRepair(Model):
    objects: list[ObjectSemantics] = Field(default_factory=list, max_length=1000)
    unresolvedReason: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def resolved_or_refused(self):
        if self.unresolvedReason and self.objects:
            raise ValueError("无法安全修复时只说明原因，不同时返回对象修改")
        return self
