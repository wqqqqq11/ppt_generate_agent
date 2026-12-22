"""Shared validation primitives for the native PPTX and teaching contracts."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

Id = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,80}$")]
Short = Annotated[str, StringConstraints(max_length=160)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
