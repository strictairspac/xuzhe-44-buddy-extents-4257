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
