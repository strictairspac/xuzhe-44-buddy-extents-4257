from sqlalchemy import Connection

from .allocator import BuddyArena
from .inputs import Action, Discard, Import
from .mapping import describe
from .oracle import admission


def apply(connection: Connection, arena: BuddyArena, action: Action) -> dict:
    if isinstance(action, Discard):
        allocation, merges = arena.discard(action.clip_id)
        return {
            "status": "discarded" if allocation else "clip_not_found",
            "merges": merges,
            "allocation": describe(allocation, arena.chunk_mib) if allocation else None,
        }
    status, target, available = arena.assessment(action.clip_id, action.mib)
    if status != admission(connection, 1 << arena.order, action.clip_id, 1 << target):
        raise RuntimeError("准入结果与独立逐页参考不一致")
    outcome = {"status": status, "requested_mib": action.mib, "required_order": target}
    if isinstance(action, Import) and available is not None:
        allocation, splits = arena.admit(action.clip_id, action.mib, target, available)
        outcome.update(status="allocated", splits=splits, allocation=describe(allocation, arena.chunk_mib))
    return outcome
