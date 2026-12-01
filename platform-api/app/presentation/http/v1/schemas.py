"""Base schema shared by every v1 request and response model."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

#: A level code of the school, e.g. ``p4``, ``jss2``, ``ss3`` (see ``GET /grade-levels``).
LevelCode = Annotated[
    str,
    Field(
        min_length=1,
        max_length=16,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
        examples=["jss1"],
        description="A level code of the school (see GET /api/v1/grade-levels).",
    ),
]
LEVEL_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,15}$"


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, from_attributes=True)


class PageMeta(ApiModel):
    next_cursor: str | None
