"""Resolved object-targeted animation steps, shared by web playback and PPTX export."""

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.common import Id, Model


class AnimationTarget(Model):
    kind: Literal["element", "decoration"]
    id: Id


class AnimationAction(Model):
    property: Literal["opacity", "translateY", "scale", "clipCircle", "randomBars"]
    fromValue: float = Field(ge=-2, le=2)
    toValue: float = Field(ge=-2, le=2)

    @model_validator(mode="after")
    def bounded_values(self):
        if self.property != "translateY" and not (
            0 <= self.fromValue <= 1 and 0 <= self.toValue <= 1
        ):
            raise ValueError("透明度、缩放和裁切参数必须在 0–1 内")
        return self


class PresentationEffect(Model):
    id: Id
    actions: list[AnimationAction] = Field(default_factory=list, max_length=8)
    durationMs: int = Field(ge=0, le=30000)
    delayMs: int = Field(ge=0, le=30000)
    nativeFilter: Literal["fade", "circle(in)", "randombar(horizontal)"] | None = None
    presetID: str = Field(default="1", pattern=r"^[0-9]{1,4}$")
    presetSubtype: str = Field(default="0", pattern=r"^[0-9]{1,4}$")
    webPlayback: Literal["css", "instant"] = "instant"
    webFidelity: Literal["exact", "approximate"] = "exact"


class TargetAnimation(Model):
    target: AnimationTarget
    operation: Literal["enter", "show", "hide"]
    effect: PresentationEffect


class PresentationStep(Model):
    id: Id
    trigger: Literal["click"] = "click"
    animations: list[TargetAnimation] = Field(min_length=1, max_length=128)


class PageTimeline(Model):
    initialHidden: list[AnimationTarget] = Field(default_factory=list, max_length=128)
    steps: list[PresentationStep] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def unique_steps(self):
        hidden = [(target.kind, target.id) for target in self.initialHidden]
        if len(set(hidden)) != len(hidden):
            raise ValueError("初始隐藏目标不能重复")
        for step in self.steps:
            targets = [(item.target.kind, item.target.id) for item in step.animations]
            if len(set(targets)) != len(targets):
                raise ValueError("同一步骤不能重复操作同一对象")
        if len({step.id for step in self.steps}) != len(self.steps):
            raise ValueError("动画步骤 ID 重复")
        return self
