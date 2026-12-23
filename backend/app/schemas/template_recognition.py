"""Model-facing semantic choices; native identities and formatting stay server-owned."""

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.common import Model
from app.schemas.native_template import Label, SourceField


class RecognizedObject(Model):
    objectIndex: int = Field(ge=0, le=999)
    usage: Literal["dynamic", "fixed"]
    sources: list[SourceField] = Field(default_factory=list, max_length=7)
    paragraph: int | None = Field(default=None, ge=0, le=1000)
    run: int | None = Field(default=None, ge=0, le=1000)
    labelObjectIndex: int | None = Field(default=None, ge=0, le=999)
    readingOrder: int = Field(default=0, ge=0, le=999)
    imageFit: Literal["contain", "cover"] = "contain"
    revealLabel: bool = False

    @model_validator(mode="after")
    def semantic_choice(self):
        if (self.usage == "dynamic") != bool(self.sources):
            raise ValueError("动态对象必须选择内容来源，固定或清理对象不能声明来源")
        if len(self.sources) != len(set(self.sources)):
            raise ValueError("同一对象不能重复声明同一来源")
        if self.run is not None and self.paragraph is None:
            raise ValueError("文字片段必须属于一个真实段落")
        if self.usage != "dynamic" and (self.paragraph is not None or self.run is not None or self.labelObjectIndex is not None):
            raise ValueError("固定和清理对象不接受局部填充配置")
        if self.revealLabel and self.sources != ["imageLabel"]:
            raise ValueError("revealLabel 只用于明确作为答案揭示的图片说明")
        return self


class RecognizedPage(Model):
    name: Label
    role: Literal["cover", "body", "contents", "ending", "reference"]
    reason: str = Field(min_length=1, max_length=1000)
    inheritedContentSafe: bool = True
    objects: list[RecognizedObject] = Field(max_length=1000)
