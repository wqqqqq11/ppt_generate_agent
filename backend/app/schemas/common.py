"""Shared validation primitives, references and canvas geometry."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Id = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]
Short = Annotated[str, StringConstraints(max_length=160)]
Text = Annotated[str, StringConstraints(max_length=12000)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class VersionRef(Model):
    id: Id
    version: str = "1.0.0"


class Frame(Model):
    x: float = Field(ge=0, le=1280)
    y: float = Field(ge=0, le=720)
    w: float = Field(gt=0, le=1280)
    h: float = Field(gt=0, le=720)


class Canvas(Model):
    widthPx: Literal[1280] = 1280
    heightPx: Literal[720] = 720
    cssPxPerInch: Literal[96] = 96
