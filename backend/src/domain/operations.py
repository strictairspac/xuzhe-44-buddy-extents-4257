from sqlalchemy import Connection

from .allocator import BuddyArena
from .inputs import Action, Air, Discard, Import, Inspect, Relocate
from .mapping import describe, validate
from .oracle import admission, reconcile
from .relocation import plan
from .workspace import install_extents


def apply(connection: Connection, arena: BuddyArena, action: Action) -> dict:
    if isinstance(action, Discard):
        allocation, merges = arena.discard(action.clip_id)
        return {
            "status": "discarded" if allocation else "clip_not_found",
            "merges": merges,
            "allocation": describe(allocation, arena.chunk_mib) if allocation else None,
        }
    if isinstance(action, Air):
        block = arena.live.get(action.clip_id)
        if block is None:
            return {"status": "clip_not_found", "playing": action.playing}
        arena.set_playing(action.clip_id, action.playing)
        return {"status": "air_marked" if action.playing else "ground_marked",
                "playing": action.playing,
                "allocation": describe(arena.live[action.clip_id], arena.chunk_mib)}

    status, target, available = arena.assessment(action.clip_id, action.mib)
    if status != admission(connection, 1 << arena.order, action.clip_id, 1 << target):
        raise RuntimeError("准入结果与独立逐页参考不一致")
    outcome = {"status": status, "requested_mib": action.mib, "required_order": target}
    admits = isinstance(action, (Import, Relocate))
    wants_moves = isinstance(action, Relocate) or action.relocate
    if admits and available is not None:
        allocation, splits = arena.admit(action.clip_id, action.mib, target, available,
                                         playing=action.playing)
        outcome.update(status="allocated", splits=splits,
                       allocation=describe(allocation, arena.chunk_mib))
        if wants_moves:
            outcome["relocation"] = _no_move_needed(target, allocation.start)
    elif wants_moves:
        outcome.update(_recover(connection, arena, action, status, target))
    return outcome


def _no_move_needed(target: int, start: int) -> dict:
    return {"status": "no_move_needed", "required_order": target, "moves": [],
            "moved_pages": 0, "moves_used": 0, "allocation_start": start,
            "reason": "现有空块即可容纳，无需搬迁"}


def _recover(connection: Connection, arena: BuddyArena, action: Action, status: str, target: int) -> dict:
    """Plan moves that free a compliant block; an inspect only previews them.

    The whole move plan plus the long clip is built on a copy first. Only after
    its extents are written out and reconcile page-by-page against the copy do
    we adopt it, so the moves and the admission take effect together and an
    interrupted step leaves the library untouched.
    """
    attempt = plan(arena, action.clip_id, action.mib)
    detail = attempt.as_dict()
    if attempt.status == "admissible":
        return {"relocation": detail, "status": status, "reason": "现有空块即可容纳，无需搬迁"}
    if attempt.status != "recoverable":
        return {"relocation": detail, "status": status,
                "reason": attempt.reason or "没有可行搬迁排法"}
    if isinstance(action, Inspect):
        return {"relocation": detail, "status": status,
                "reason": "搬迁排法可行；仅预览，库况未改动"}

    trial = attempt.layout.copy()
    allocation, splits = trial.admit(action.clip_id, action.mib, target, attempt.level,
                                     playing=action.playing)
    projected = validate(trial)
    install_extents(connection, projected)
    audit = reconcile(connection, _rows(projected), 1 << arena.order)
    arena.adopt(trial)
    return {
        "status": "allocated",
        "splits": splits,
        "allocation": describe(allocation, arena.chunk_mib),
        "relocation": detail,
        "reconciliation": audit,
    }


def _rows(state) -> list[tuple[int, int, str | None]]:
    return [(extent.start, extent.end, extent.owner) for extent in state]
