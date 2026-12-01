from sqlalchemy import Connection, text


def coverage(connection: Connection, page_count: int, free_pages: int) -> None:
    rows = connection.execute(text("""
        SELECT p.page_id, COUNT(e.extent_start) AS matches,
               SUM(CASE WHEN e.extent_start IS NOT NULL AND e.clip_id IS NULL THEN 1 ELSE 0 END) AS free
        FROM archive_pages p
        LEFT JOIN archive_extents e ON p.page_id >= e.extent_start AND p.page_id < e.extent_end
        GROUP BY p.page_id ORDER BY p.page_id
    """)).all()
    if len(rows) != page_count or any(matches != 1 for _, matches, _ in rows):
        raise RuntimeError("逐页覆盖核验失败")
    if sum(free for _, _, free in rows) != free_pages:
        raise RuntimeError("逐页统计的空闲页数不一致")


def admission(connection: Connection, count: int, clip_id: str, requested_pages: int) -> str:
    occupied = set()
    owners = set()
    for start, end, clip in connection.execute(text("""
        SELECT extent_start, extent_end, clip_id FROM archive_extents
        WHERE clip_id IS NOT NULL
    """)):
        owners.add(clip)
        occupied.update(range(start, end))
    if clip_id in owners:
        return "clip_already_loaded"
    if requested_pages > count:
        return "exceeds_arena"
    for start in range(0, count, requested_pages):
        if occupied.isdisjoint(range(start, start + requested_pages)):
            return "admissible"
    return "insufficient_free" if count - len(occupied) < requested_pages else "fragmented"


def reconcile(connection: Connection, expected: list[tuple[int, int, str | None]], page_count: int) -> dict:
    """Page-by-page audit of addresses and ownership against the projected layout.

    Every page must be covered exactly once; the owner of each page must match
    the projected extent list, giving the per-page address-and-ownership check
    that relocation and the long-clip admission depend on.
    """
    rows = connection.execute(text("""
        SELECT p.page_id, COUNT(e.extent_start) AS matches, MAX(e.clip_id) AS owner
        FROM archive_pages p
        LEFT JOIN archive_extents e ON p.page_id >= e.extent_start AND p.page_id < e.extent_end
        GROUP BY p.page_id ORDER BY p.page_id
    """)).all()
    wanted: list[str | None] = []
    for start, end, owner in expected:
        wanted.extend([owner] * (end - start))
    if len(rows) != page_count or len(wanted) != page_count:
        raise RuntimeError("搬迁后逐页对账数量不一致")
    for page_id, matches, owner in rows:
        if matches != 1 or owner != wanted[page_id]:
            raise RuntimeError("搬迁后逐页对账的地址或归属不符")
    return {
        "pages_checked": page_count,
        "occupied_pages": sum(1 for owner in wanted if owner is not None),
        "free_pages": sum(1 for owner in wanted if owner is None),
        "matched": True,
    }
