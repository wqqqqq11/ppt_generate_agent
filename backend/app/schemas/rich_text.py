"""Text assignments may select native run styles, never invent formatting."""

from pydantic import Field

from app.schemas.common import Id, Model


class NativeTextFragment(Model):
    run: int = Field(ge=0, le=999)
    text: str = Field(max_length=12000)


class NativeTextFormatting(Model):
    slotId: Id
    paragraphs: list[list[NativeTextFragment] | None] = Field(default_factory=list, max_length=20)
