from dataclasses import dataclass


@dataclass(frozen=True)
class Allocation:
    start: int
    order: int
    mib: int
    playing: bool = False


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

    def copy(self) -> "BuddyArena":
        clone = BuddyArena(self.order, self.chunk_mib)
        clone.free = [set(starts) for starts in self.free]
        clone.live = dict(self.live)
        return clone

    @classmethod
    def restore(cls, order: int, chunk_mib: int, live: dict[str, "Allocation"]) -> "BuddyArena":
        """Build the unique valid arena for a set of fixed clip placements."""
        arena = cls(order, chunk_mib)
        arena.free = [set() for _ in range(order + 1)]
        total = 1 << order
        spans = []
        for clip_id, block in live.items():
            width = 1 << block.order
            if block.order < 0 or block.order > order:
                raise ValueError(f"片段 {clip_id} 的块阶超出块库层级")
            if block.start < 0 or block.start % width or block.start + width > total:
                raise ValueError(f"片段 {clip_id} 的地址与块宽无法放进块库")
            spans.append((block.start, block.start + width))
        spans.sort()
        position = 0
        for start, end in spans:
            if start < position:
                raise ValueError("片段区间互相重叠")
            arena._release_gap(position, start)
            position = end
        arena._release_gap(position, total)
        arena.live = dict(live)
        return arena

    def adopt(self, other: "BuddyArena") -> None:
        """Take over a planned layout in one atomic step, keeping identity."""
        if (other.order, other.chunk_mib) != (self.order, self.chunk_mib):
            raise RuntimeError("不能把另一个块库的布局搬进当前块库")
        self.free = [set(starts) for starts in other.free]
        self.live = dict(other.live)

    def set_playing(self, clip_id: str, playing: bool) -> Allocation | None:
        block = self.live.get(clip_id)
        if block is None or block.playing == playing:
            return block
        updated = Allocation(block.start, block.order, block.mib, playing)
        self.live[clip_id] = updated
        return updated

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

    def admit(self, clip_id: str, mib: int, target: int, level: int, playing: bool = False) -> tuple[Allocation, list[dict]]:
        start = min(self.free[level])
        self.free[level].remove(start)
        splits = []
        while level > target:
            level -= 1
            sibling = start + (1 << level)
            self.free[level].add(sibling)
            splits.append({"order": level, "left": start, "right": sibling})
        allocation = Allocation(start, target, mib, playing)
        self.live[clip_id] = allocation
        return allocation, splits

    def region_free(self, start: int, width: int) -> bool:
        """True when every page of an aligned region is currently free."""
        if width <= 0 or width & (width - 1) or start < 0 or start % width:
            return False
        if start + width > 1 << self.order:
            return False
        for order, starts in enumerate(self.free):
            block = 1 << order
            if block < width:
                continue
            for base in starts:
                if base <= start and start + width <= base + block:
                    return True
        return False

    def region_aligned(self, start: int, width: int) -> bool:
        """True when `start` is a block boundary for a `width`-page region."""
        return (
            width > 0 and width & (width - 1) == 0 and start >= 0 and start % width == 0
            and start + width <= 1 << self.order
        )

    def relocate(self, clip_id: str, to_start: int) -> tuple[Allocation, Allocation]:
        """Move a loaded clip to another aligned block free at this instant.

        The destination need not be a whole free buddy; it only has to lie in
        free space, so a clip may be seated in part of a larger free block.
        """
        block = self.live.get(clip_id)
        if block is None:
            raise RuntimeError("搬迁的片段并不在库中")
        width = 1 << block.order
        if not self.region_aligned(to_start, width):
            raise RuntimeError("搬迁目标地址与块宽不匹配")
        if not self.region_free(to_start, width):
            raise RuntimeError("搬迁目标块当时并不空闲")
        del self.live[clip_id]
        self._release(block.start, block.order)
        self._occupy(to_start, block.order)
        moved = Allocation(to_start, block.order, block.mib, block.playing)
        self.live[clip_id] = moved
        return block, moved

    def _occupy(self, start: int, order: int) -> None:
        level, base = order, start
        while level <= self.order:
            if base in self.free[level]:
                break
            level += 1
            base = start - start % (1 << level)
        else:
            raise RuntimeError("搬迁目标块当时并不空闲")
        self.free[level].remove(base)
        self._release_gap(base, start)
        self._release_gap(start + (1 << order), base + (1 << level))

    def _release_gap(self, start: int, end: int) -> None:
        while start < end:
            width = 1
            while start % (width << 1) == 0 and start + (width << 1) <= end:
                width <<= 1
            self.free[width.bit_length() - 1].add(start)
            start += width

    def _release(self, start: int, level: int) -> list[dict]:
        merges = []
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
        return merges

    def discard(self, clip_id: str) -> tuple[Allocation | None, list[dict]]:
        allocation = self.live.pop(clip_id, None)
        if allocation is None:
            return None, []
        return allocation, self._release(allocation.start, allocation.order)
