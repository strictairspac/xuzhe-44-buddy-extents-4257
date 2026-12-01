from dataclasses import asdict, dataclass

from .allocator import Allocation, BuddyArena


@dataclass(frozen=True)
class Extent:
    start: int
    end: int
    owner: str | None


def extents(arena: BuddyArena) -> list[Extent]:
    allocated = [
        Extent(block.start, block.start + (1 << block.order), clip_id)
        for clip_id, block in arena.live.items()
    ]
    free = [Extent(start, start + (1 << order), None)
            for order, blocks in enumerate(arena.free) for start in blocks]
    return sorted(allocated + free, key=lambda extent: extent.start)


def validate(arena: BuddyArena) -> list[Extent]:
    all_extents = extents(arena)
    position = 0
    for extent in all_extents:
        width = extent.end - extent.start
        if not width or width & (width - 1) or extent.start % width:
            raise RuntimeError("区间未遵守二次幂对齐")
        if extent.start != position:
            raise RuntimeError("地址空间有重叠或空洞")
        position = extent.end
    if position != 1 << arena.order:
        raise RuntimeError("分配器地址空间不守恒")
    for order, starts in enumerate(arena.free):
        if any((start ^ (1 << order)) in starts for start in starts):
            raise RuntimeError("存在尚未合并的空闲伙伴")
    return all_extents


def snapshot(arena: BuddyArena) -> dict:
    total = 1 << arena.order
    free = arena.free_pages()
    largest = max((1 << index for index, slots in enumerate(arena.free) if slots), default=0)
    overhead_mib = sum((1 << block.order) * arena.chunk_mib - block.mib for block in arena.live.values())
    return {
        "arena_pages": total,
        "free_pages": free,
        "used_pages": total - free,
        "largest_free_pages": largest,
        "internal_overhead_mib": overhead_mib,
    }


def describe(allocation: Allocation, chunk_mib: int) -> dict:
    return {"start": allocation.start, "order": allocation.order, "mib": allocation.mib,
            "reserved_mib": (1 << allocation.order) * chunk_mib}


def as_rows(extent_list: list[Extent]) -> list[dict]:
    return [asdict(extent) for extent in extent_list]
