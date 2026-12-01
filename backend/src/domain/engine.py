from sqlalchemy import Engine

from .allocator import BuddyArena
from .inputs import Payload
from .mapping import as_rows, snapshot, validate
from .operations import apply
from .oracle import coverage
from .workspace import install_extents, storage


def compute(payload: Payload, db: Engine) -> dict:
    arena = BuddyArena(payload.arena_order, payload.chunk_mib)
    count = 1 << arena.order
    trail = []
    relocations = []
    with db.begin() as connection, storage(connection, count):
        state = validate(arena)
        install_extents(connection, state)
        for step, action in enumerate(payload.actions, 1):
            result = apply(connection, arena, action)
            state = validate(arena)
            summary = snapshot(arena)
            install_extents(connection, state)
            coverage(connection, count, summary["free_pages"])
            trail.append({
                "step": step, "action": action.action, "clip_id": action.clip_id,
                **result, "space": summary,
            })
            if "relocation" in result:
                relocations.append({
                    "step": step, "action": action.action, "clip_id": action.clip_id,
                    **result["relocation"],
                    "status": result["status"],
                    "reason": result.get("reason"),
                })
    return {"chunk_mib": payload.chunk_mib, "trail": trail, "relocations": relocations,
            "final_map": as_rows(state), "matches_page_reference": True}
