from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


ClipId = Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,31}$")]


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Import(StrictRecord):
    action: Literal["import"]
    clip_id: ClipId
    mib: int = Field(ge=1, le=65_536)


class Discard(StrictRecord):
    action: Literal["discard"]
    clip_id: ClipId


class Inspect(StrictRecord):
    action: Literal["inspect"]
    clip_id: ClipId
    mib: int = Field(ge=1, le=65_536)


Action = Annotated[Import | Discard | Inspect, Field(discriminator="action")]


class Payload(StrictRecord):
    arena_order: int = Field(ge=0, le=10)
    chunk_mib: int = Field(ge=1, le=64)
    actions: list[Action] = Field(min_length=1, max_length=160)
