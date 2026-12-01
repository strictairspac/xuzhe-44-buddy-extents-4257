from dataclasses import dataclass


@dataclass(frozen=True)
class Allocation:
    start: int
    order: int
    mib: int


def order_required(mib: int, chunk_mib: int) -> int:
    pages = (mib + chunk_mib - 1) // chunk_mib
    return (pages - 1).bit_length()


class BuddyArena:
    def __init__(self, order: int, chunk_mib: int):
        self.order = order
        self.chunk_mib = chunk_mib
        self.free: list[set[int]] = [set() for _ in range(order + 1)]
        self.free[order].add(0)
        self.live: dict[str, Allocation] = {}

    def free_pages(self) -> int:
        return sum(len(starts) * (1 << order) for order, starts in enumerate(self.free))

    def assessment(self, clip_id: str, mib: int) -> tuple[str, int, int | None]:
        target = order_required(mib, self.chunk_mib)
        if clip_id in self.live:
            return "clip_already_loaded", target, None
        if target > self.order:
            return "exceeds_arena", target, None
        level = next((order for order in range(target, self.order + 1) if self.free[order]), None)
        if level is not None:
            return "admissible", target, level
        insufficient = self.free_pages() < 1 << target
        return ("insufficient_free" if insufficient else "fragmented"), target, None

    def admit(self, clip_id: str, mib: int, target: int, level: int) -> tuple[Allocation, list[dict]]:
        start = min(self.free[level])
        self.free[level].remove(start)
        splits = []
        while level > target:
            level -= 1
            sibling = start + (1 << level)
            self.free[level].add(sibling)
            splits.append({"order": level, "left": start, "right": sibling})
        allocation = Allocation(start, target, mib)
        self.live[clip_id] = allocation
        return allocation, splits

    def discard(self, clip_id: str) -> tuple[Allocation | None, list[dict]]:
        allocation = self.live.pop(clip_id, None)
        merges = []
        if allocation is None:
            return None, merges
        start, level = allocation.start, allocation.order
        while level < self.order:
            partner = start ^ (1 << level)
            if partner not in self.free[level]:
                break
            self.free[level].remove(partner)
            new_start = min(start, partner)
            merges.append({"order": level + 1, "left": new_start, "right": max(start, partner)})
            start = new_start
            level += 1
        self.free[level].add(start)
        return allocation, merges
