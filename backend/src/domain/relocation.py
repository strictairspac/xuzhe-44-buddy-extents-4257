"""Fragmentation recovery for a long clip: relocate other clips, then admit it.

Semantics, in the order the projection team asked for:

* Only the ``relocate`` action (or an ``inspect`` that opts in) recovers. The
  long clip itself never moves; existing clips do.
* Clips on air keep their original address and can never be part of a move.
* Every move must land in a compliant block -- an aligned power-of-two region
  free at the instant that move happens. Space vacated by an earlier move in
  the same plan may be used by a later move; space depending on a later move
  may not.
* At most two moves are used.
* Among all move sequences that let the long clip in, the plan with the least
  cumulative moved pages wins; ties prefer fewer moves and then the earliest
  addresses.
* If the long clip still cannot fit, nothing moves and the outcome says why.

To fit, the long clip needs one aligned block of ``size`` pages free. Any final
layout with such a block must move every clip overlapping it, so the planner
walks the aligned ``size``-page regions and the clips overlapping each. With
one or two occupants it seats them in free space outside the region; when a
sole occupant has no destination of its own, it may instead be freed by moving
one earlier clip into a free block first, whose vacated space then coalesces
into the block the occupant needs. Both kinds of plan cost at most two moves.
"""

from dataclasses import dataclass, field

from .allocator import BuddyArena, order_required

MAX_MOVES = 2
MAX_STARTS = 512


@dataclass(frozen=True)
class Move:
    clip_id: str
    mib: int
    order: int
    from_start: int
    to_start: int

    @property
    def pages(self) -> int:
        return 1 << self.order

    def as_dict(self) -> dict:
        return {
            "clip_id": self.clip_id, "mib": self.mib, "order": self.order,
            "from_start": self.from_start, "to_start": self.to_start,
            "pages": self.pages,
        }


@dataclass
class Plan:
    status: str
    target: int
    reason: str | None = None
    moves: list[Move] = field(default_factory=list)
    layout: BuddyArena | None = None
    start: int | None = None
    level: int | None = None

    @property
    def moved_pages(self) -> int:
        return sum(move.pages for move in self.moves)

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "required_order": self.target,
            "moves": [move.as_dict() for move in self.moves],
            "moved_pages": self.moved_pages,
            "moves_used": len(self.moves),
            "allocation_start": self.start,
            "reason": self.reason,
        }


def fresh_block(arena: BuddyArena, size: int) -> tuple[int, int] | None:
    """Smallest free block an ordinary import would take; mirrors assessment()."""
    target = size.bit_length() - 1
    level = next((order for order in range(target, arena.order + 1) if arena.free[order]), None)
    if level is None:
        return None
    return min(arena.free[level]), level


def _overlaps(start: int, width: int, other_start: int, other_width: int) -> bool:
    return start < other_start + other_width and other_start < start + width


def _starts(arena: BuddyArena, order: int, region: tuple[int, int],
            limit: int = MAX_STARTS) -> list[int]:
    """Aligned starts where a block of this order fits in free space outside `region`."""
    width = 1 << order
    region_start, region_size = region
    found: list[int] = []
    for base_order, starts in enumerate(arena.free):
        block = 1 << base_order
        if base_order < order:
            continue
        for base in sorted(starts):
            for start in range(base, base + block, width):
                if _overlaps(start, width, region_start, region_size):
                    continue
                found.append(start)
                if len(found) >= limit:
                    return found
    return found


def _seat(trial: BuddyArena, clip_id: str, to_start: int) -> Move:
    block = trial.live[clip_id]
    move = Move(clip_id, block.mib, block.order, block.start, to_start)
    trial.relocate(clip_id, to_start)
    return move


def _rank(moves: list[Move]) -> tuple:
    return (sum(move.pages for move in moves), len(moves),
            tuple((move.from_start, move.clip_id, move.to_start) for move in moves))


def _region_occupants(arena: BuddyArena, start: int, size: int) -> list[str]:
    return [
        clip_id for clip_id, block in sorted(arena.live.items())
        if _overlaps(block.start, 1 << block.order, start, size)
    ]


def _regions(arena: BuddyArena, size: int):
    for start in range(0, 1 << arena.order, size):
        yield start, _region_occupants(arena, start, size)


def _attempt_region(arena: BuddyArena, size: int, start: int,
                    occupants: list[str]) -> tuple[BuddyArena, list[Move]] | None:
    """Move every occupant out of the region, each into a block free right now.

    Occupants may compete for the same free space, so destinations are tried
    with backtracking. With at most two occupants this stays small; the first
    arrangement found is valid because every occupant has a fixed footprint, so
    any feasible arrangement moves the same pages.
    """
    if any(arena.live[clip_id].playing for clip_id in occupants):
        return None
    region = (start, size)
    ordered = sorted(occupants, key=lambda clip_id: (arena.live[clip_id].order, arena.live[clip_id].start),
                     reverse=True)
    return _seat_all(arena, ordered, region, [])


def _seat_all(trial: BuddyArena, pending: list[str], region: tuple[int, int],
              moves: list[Move]) -> tuple[BuddyArena, list[Move]] | None:
    if not pending:
        return trial, moves
    clip_id = pending[0]
    order = trial.live[clip_id].order
    for to_start in _starts(trial, order, region):
        following = trial.copy()
        move = _seat(following, clip_id, to_start)
        found = _seat_all(following, pending[1:], region, moves + [move])
        if found is not None:
            return found
    return None


def _commit(trial: BuddyArena, helpers: list[Move], occupant: str, x_start: int) -> tuple[BuddyArena, list[Move]]:
    occupant_move = _seat(trial, occupant, x_start)
    return trial, helpers + [occupant_move]


def _attempt_helper(arena: BuddyArena, size: int, start: int,
                    occupant: str) -> tuple[BuddyArena, list[Move]] | None:
    """Free a block for the sole occupant's move by moving one helper clip first.

    Moving the occupant's own source block cannot help (it is inside the target
    region), so the helper must move into a free block outside the region. Its
    vacated source can then coalesce with neighbouring free space to give the
    occupant a destination.
    """
    region = (start, size)
    x_order = arena.live[occupant].order
    if _starts(arena, x_order, region, limit=1):
        return None  # occupant could already leave directly; handled by direct plans
    helpers = sorted(
        (clip_id for clip_id in arena.live
         if clip_id != occupant and not arena.live[clip_id].playing
         and _starts(arena, arena.live[clip_id].order, region, limit=1)),
        key=lambda clip_id: (arena.live[clip_id].order, arena.live[clip_id].start),
    )
    for helper in helpers:
        for helper_start in _starts(arena, arena.live[helper].order, region):
            middle = arena.copy()
            helper_move = _seat(middle, helper, helper_start)
            for x_start in _starts(middle, x_order, region):
                final = middle.copy()
                trial, moves = _commit(final, [helper_move], occupant, x_start)
                if fresh_block(trial, size) is not None:
                    return trial, moves
    return None


def plan(arena: BuddyArena, clip_id: str, mib: int) -> Plan:
    target = order_required(mib, arena.chunk_mib)
    if clip_id in arena.live:
        return Plan("clip_already_loaded", target, reason="片段已在库中")
    if target > arena.order:
        return Plan("exceeds_arena", target, reason="片段超出整个块库")
    size = 1 << target
    if arena.free_pages() < size:
        return Plan("insufficient_free", target, reason="总空闲页数不足以容纳长片")
    immediate = fresh_block(arena, size)
    if immediate is not None:
        return Plan("admissible", target, start=immediate[0], level=immediate[1], layout=arena.copy())
    if not any(not block.playing for block in arena.live.values()):
        return Plan("fragmented", target, reason="在播片段不能搬迁，没有可搬的片段")

    best: tuple[tuple, BuddyArena, list[Move]] | None = None
    for start, occupants in _regions(arena, size):
        if not occupants or len(occupants) > MAX_MOVES:
            continue
        attempt = _attempt_region(arena, size, start, occupants)
        if attempt is not None:
            best = _better(best, attempt)
    # A single occupant that cannot leave directly may still leave after one
    # helper clip frees a neighbouring block; that still spends both moves, so
    # compare it against the direct plans rather than keeping it only as a
    # fallback -- moving a small helper can beat moving a larger second occupant.
    for start, occupants in _regions(arena, size):
        if len(occupants) != 1 or arena.live[occupants[0]].playing:
            continue
        attempt = _attempt_helper(arena, size, start, occupants[0])
        if attempt is not None:
            best = _better(best, attempt)
    if best is not None:
        _, layout, moves = best
        found = fresh_block(layout, size)
        if found is not None:
            return Plan("recoverable", target, moves=moves, layout=layout,
                        start=found[0], level=found[1])
    return Plan("fragmented", target,
                reason=f"最多搬 {MAX_MOVES} 次仍腾不出 {size} 页的合规块，库况保持不变")


def _better(best, attempt):
    """Keep the plan with the lower (moved pages, move count, address) ranking."""
    layout, moves = attempt
    ranking = _rank(moves)
    if best is None or ranking < best[0]:
        return ranking, layout, moves
    return best
