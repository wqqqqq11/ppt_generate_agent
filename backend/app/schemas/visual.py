"""Shared, strictly typed visual properties for templates and document overrides."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.schemas.common import Model

Color = Annotated[str, StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$")]
Token = Annotated[str, StringConstraints(pattern=r"^\{(?:palette|scale|space)\.[A-Za-z0-9_-]+\}$")]
Paint = Color | Token
HorizontalAlign = Literal["left", "center", "right"]
VerticalAlign = Literal["top", "middle", "bottom"]
FontName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Insets(Model):
    left: float = Field(default=0, ge=0, le=256)
    top: float = Field(default=0, ge=0, le=256)
    right: float = Field(default=0, ge=0, le=256)
    bottom: float = Field(default=0, ge=0, le=256)


class ObjectVisual(Model):
    """Optional properties compose with package defaults; unknown properties stay forbidden."""

    color: Paint | None = None
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    fontFamily: FontName | None = None
    align: HorizontalAlign | None = None
    valign: VerticalAlign | None = None
    padding: Insets | None = None
    opacity: float | None = Field(default=None, ge=0, le=1)
    rotationDeg: float | None = Field(default=None, ge=-360, le=360)
    flipH: bool | None = None
    flipV: bool | None = None
