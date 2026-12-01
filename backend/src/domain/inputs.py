from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


ClipId = Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,31}$")]


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Import(StrictRecord):
    action: Literal["import"]
    clip_id: ClipId
    mib: int = Field(ge=1, le=65_536)
    # A clip imported as playing is on air at once and never takes part in a move.
    playing: bool = False
    # Opt in to relocating other clips when this import lands on fragmentation.
    relocate: bool = False


class Discard(StrictRecord):
    action: Literal["discard"]
    clip_id: ClipId


class Inspect(StrictRecord):
    action: Literal["inspect"]
    clip_id: ClipId
    mib: int = Field(ge=1, le=65_536)
    # Dry-run the relocation planner for this clip and report the arrangement,
    # without moving anything.
    relocate: bool = False


class Relocate(StrictRecord):
    """Admit a long clip after relocating other clips, in one step."""

    action: Literal["relocate"]
    clip_id: ClipId
    mib: int = Field(ge=1, le=65_536)
    playing: bool = False


class Air(StrictRecord):
    """Mark a loaded clip as on air, or back on the ground, without moving it."""

    action: Literal["air"]
    clip_id: ClipId
    playing: bool = True


Action = Annotated[Import | Discard | Inspect | Relocate | Air, Field(discriminator="action")]


class Payload(StrictRecord):
    arena_order: int = Field(ge=0, le=10)
    chunk_mib: int = Field(ge=1, le=64)
    actions: list[Action] = Field(min_length=1, max_length=160)
