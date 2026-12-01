import re
import sqlite3

import pytest

from src.domain.allocator import Allocation, BuddyArena
from src.domain.inputs import Air, Import, Inspect, Payload, Relocate
from src.domain.mapping import extents, snapshot, validate
from src.domain.operations import apply
from src.domain.relocation import fresh_block, plan


class RowSet(list):
    def all(self):
        return list(self)


class Archive:
    """SQLite stand-in for the temporary archive tables and page oracle."""

    def __init__(self, page_count: int):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE archive_pages (page_id INTEGER PRIMARY KEY)")
        self.db.execute("CREATE TABLE archive_extents (extent_start INTEGER PRIMARY KEY, "
                        "extent_end INTEGER NOT NULL, clip_id TEXT)")
        self.db.executemany("INSERT INTO archive_pages VALUES (?)",
                            [(page,) for page in range(page_count)])

    def execute(self, statement, parameters=None):
        raw = str(statement)
        sql = re.sub(r":(\w+)", "?", raw)
        names = [match.group(1) for match in re.finditer(r":(\w+)", raw)]
        if parameters is None:
            parameters = []
        elif isinstance(parameters, list) and parameters and isinstance(parameters[0], dict):
            self.db.executemany(sql, [tuple(row[name] for name in names) for row in parameters])
            return RowSet()
        elif isinstance(parameters, list) and parameters and isinstance(parameters[0], (tuple, list)):
            self.db.executemany(sql, parameters)
            return RowSet()
        elif isinstance(parameters, dict):
            parameters = [parameters[name] for name in names]
        try:
            return RowSet(self.db.execute(sql, parameters).fetchall())
        except sqlite3.OperationalError:
            raise sqlite3.OperationalError(f"{sql} | params={parameters}")

    def install(self, arena: BuddyArena) -> None:
        self.db.execute("DELETE FROM archive_extents")
        from src.domain.workspace import install_extents
        install_extents(self, validate(arena))


def run(arena: BuddyArena, action):
    archive = Archive(1 << arena.order)
    archive.install(arena)
    return apply(archive, arena, action)


def tiles(arena: BuddyArena) -> dict[str, tuple[int, int]]:
    return {clip_id: (block.start, block.order) for clip_id, block in sorted(arena.live.items())}


def load(arena: BuddyArena, *clips: tuple[str, int]) -> None:
    for clip_id, mib in clips:
        _, target, available = arena.assessment(clip_id, mib)
        assert available is not None
        arena.admit(clip_id, mib, target, available)


def fragmented() -> BuddyArena:
    """8 pages of 4 MiB; SUN-B and MOON-D sit at 2 and 6, leaving 0..2 and 4..6 free."""
    arena = BuddyArena(3, 4)
    load(arena, ("SUN-A", 7), ("SUN-B", 8), ("MOON-C", 7), ("MOON-D", 8))
    arena.discard("SUN-A")
    arena.discard("MOON-C")
    return arena


def test_fragmented_library_refuses_long_clip_without_moving():
    arena = fragmented()
    before = tiles(arena)
    status, target, available = arena.assessment("METEOR", 13)
    assert (status, target, available) == ("fragmented", 2, None)
    assert tiles(arena) == before


def test_planner_moves_the_cheaper_neighbour_into_free_block():
    arena = fragmented()
    proposal = plan(arena, "METEOR", 13)
    assert proposal.status == "recoverable"
    assert proposal.moved_pages == 2
    assert [(move.clip_id, move.from_start, move.to_start) for move in proposal.moves] == [
        ("SUN-B", 2, 4),
    ]
    # Planning must not mutate the library.
    assert tiles(arena) == {"SUN-B": (2, 1), "MOON-D": (6, 1)}


def test_relocate_admits_long_clip_and_keeps_moved_clip_intact():
    arena = fragmented()
    result = run(arena, Relocate(action="relocate", clip_id="METEOR", mib=13))
    assert result["status"] == "allocated"
    assert result["allocation"]["start"] == 0 and result["allocation"]["order"] == 2
    assert result["relocation"]["moved_pages"] == 2
    assert tiles(arena) == {"SUN-B": (4, 1), "MOON-D": (6, 1), "METEOR": (0, 2)}
    validate(arena)


def test_on_air_clip_is_never_moved():
    arena = fragmented()
    arena.set_playing("SUN-B", True)
    proposal = plan(arena, "METEOR", 13)
    assert proposal.status == "recoverable"
    assert all(move.clip_id != "SUN-B" for move in proposal.moves)
    assert [(move.clip_id, move.to_start) for move in proposal.moves] == [("MOON-D", 0)]
    result = run(arena, Relocate(action="relocate", clip_id="METEOR", mib=13))
    assert result["status"] == "allocated"
    assert arena.live["SUN-B"].start == 2  # untouched
    assert arena.live["MOON-D"].start == 0
    assert arena.live["METEOR"].start == 4


def test_air_action_toggles_on_air_without_moving():
    arena = fragmented()
    marked = run(arena, Air(action="air", clip_id="SUN-B"))
    assert marked["status"] == "air_marked" and arena.live["SUN-B"].playing
    grounded = run(arena, Air(action="air", clip_id="SUN-B", playing=False))
    assert grounded["status"] == "ground_marked" and not arena.live["SUN-B"].playing
    assert tiles(arena) == {"SUN-B": (2, 1), "MOON-D": (6, 1)}


def test_no_layout_fits_keeps_library_and_reports_reason():
    # 32 pages; the only free pages are two isolated single pages and a block far
    # away that cannot take a neighbour, while every loaded clip is on air.
    arena = BuddyArena.restore(5, 4, {
        "A": Allocation(0, 1, 8, playing=True),
        "B": Allocation(4, 1, 8, playing=True),
        "C": Allocation(8, 2, 16, playing=True),
        "D": Allocation(16, 2, 16, playing=True),
        "E": Allocation(24, 2, 16, playing=True),
    })
    validate(arena)
    before = tiles(arena)
    result = run(arena, Relocate(action="relocate", clip_id="LONG", mib=17))
    assert result["status"] == "fragmented"
    assert result.get("reason")
    assert result["relocation"]["moves"] == []
    assert tiles(arena) == before


def test_two_moves_required_when_one_cannot_free_a_block():
    # Long clip needs pages 0..8. A and B occupy 0..4; each free block alone
    # cannot take both neighbours, but moving A to 14 and B to 22 frees 0..8.
    arena = BuddyArena.restore(5, 4, {
        **{f"P{n}": Allocation(start, 1, 8) for n, start in enumerate(
            [8, 10, 12, 16, 18, 20, 24, 26, 28, 30], start=1)},
        "A": Allocation(0, 1, 8),
        "B": Allocation(2, 1, 8),
    })
    validate(arena)
    assert fresh_block(arena, 8) is None
    for clip_id, block in list(arena.live.items()):
        for start in range(0, 32, 1 << block.order):
            if start == block.start or not arena.region_free(start, 1 << block.order):
                continue
            trial = arena.copy()
            trial.relocate(clip_id, start)
            assert fresh_block(trial, 8) is None
    proposal = plan(arena, "LONG", 17)
    assert proposal.status == "recoverable"
    assert proposal.moved_pages == 4 and len(proposal.moves) == 2
    result = run(arena, Relocate(action="relocate", clip_id="LONG", mib=17))
    assert result["status"] == "allocated"
    assert result["relocation"]["moves_used"] == 2
    assert arena.live["LONG"].start == 0 and arena.live["LONG"].order == 3
    validate(arena)


def test_cheapest_layout_wins_among_feasible_ones():
    # Long clip needs pages 0..4. Only page 2..4 is free elsewhere; moving the
    # 2-page SMALL clears 0..4, while moving the 4-page MID would cost double.
    arena = BuddyArena.restore(4, 4, {
        "SMALL": Allocation(0, 1, 8),
        "MID": Allocation(4, 2, 16),
        "BIG": Allocation(8, 2, 16),
        "TAIL": Allocation(12, 1, 8),
    })
    validate(arena)
    assert fresh_block(arena, 4) is None
    proposal = plan(arena, "LONG", 13)
    assert proposal.status == "recoverable"
    assert proposal.moved_pages == 2
    assert [move.clip_id for move in proposal.moves] == ["SMALL"]


def test_admissible_relocate_needs_no_moves():
    arena = BuddyArena(3, 4)
    result = run(arena, Relocate(action="relocate", clip_id="A", mib=7))
    assert result["status"] == "allocated"
    assert result["relocation"]["status"] == "no_move_needed"
    assert result["relocation"]["moves"] == []


def test_plain_import_keeps_old_fragmented_verdict():
    arena = fragmented()
    result = run(arena, Import(action="import", clip_id="METEOR", mib=13))
    assert result["status"] == "fragmented"
    assert "relocation" not in result
    assert tiles(arena) == {"SUN-B": (2, 1), "MOON-D": (6, 1)}


def test_inspect_relocate_previews_without_moving():
    arena = fragmented()
    result = run(arena, Inspect(action="inspect", clip_id="METEOR", mib=13, relocate=True))
    assert result["status"] == "fragmented"
    assert result["relocation"]["status"] == "recoverable"
    assert result["relocation"]["moves"]
    assert tiles(arena) == {"SUN-B": (2, 1), "MOON-D": (6, 1)}


def test_destination_must_be_free_at_move_time():
    arena = BuddyArena.restore(4, 4, {
        "A": Allocation(0, 1, 8), "B": Allocation(8, 1, 8), "C": Allocation(10, 1, 8)})
    validate(arena)
    proposal = plan(arena, "LONG", 17)
    assert proposal.status == "recoverable"
    for move in proposal.moves:
        assert arena.region_free(move.to_start, 1 << move.order)


def test_full_relocation_keeps_space_accounting_consistent():
    arena = fragmented()
    before = snapshot(arena)
    run(arena, Relocate(action="relocate", clip_id="METEOR", mib=13))
    after = snapshot(arena)
    assert after["free_pages"] == before["free_pages"] - 4
    assert sorted(row.owner for row in extents(arena) if row.owner) == ["METEOR", "MOON-D", "SUN-B"]


def test_interrupted_adoption_leaves_library_untouched(monkeypatch):
    from src.domain import operations

    arena = BuddyArena.restore(3, 4, {"SUN-B": Allocation(2, 1, 8), "MOON-D": Allocation(6, 1, 8)})
    archive = Archive(8)
    archive.install(arena)
    before = tiles(arena)

    def interrupted(connection, expected, page_count):
        raise RuntimeError("模拟生效前中断")

    monkeypatch.setattr(operations, "reconcile", interrupted)
    with pytest.raises(RuntimeError):
        apply(archive, arena, Relocate(action="relocate", clip_id="METEOR", mib=13))
    # The engine wraps the run in one transaction, so a raise rolls back the
    # written extents too; here we assert the in-memory layout never changed.
    assert tiles(arena) == before


def test_moves_and_long_clip_take_effect_together(monkeypatch):
    arena = fragmented()
    archive = Archive(8)
    archive.install(arena)
    result = apply(archive, arena, Relocate(action="relocate", clip_id="METEOR", mib=13))
    assert result["status"] == "allocated"
    assert result["reconciliation"]["matched"] is True
    # After a successful step the long clip and its moved neighbour are both live
    # at their new addresses; nothing is half-applied.
    rows = archive.execute("SELECT extent_start, extent_end, clip_id FROM archive_extents "
                           "ORDER BY extent_start").all()
    owners = [(start, end, clip) for start, end, clip in rows if clip]
    assert ("SUN-B", 4) in {(clip, start) for start, _, clip in owners}
    assert ("METEOR", 0) in {(clip, start) for start, _, clip in owners}


def test_helper_move_coalesces_space_for_the_occupant():
    # 32 pages, need 8 (order 3). C4 (order 2) occupies 12..16; the 8-page run
    # 8..16 is the only place the long clip can go, and 8..12 is already free.
    # C4's only free order-2 destination outside 8..16 is 20..24, but 22..24 is
    # held by C8. C8 moves first (into free 4..6) -> 20..24 becomes free -> C4
    # moves there -> 8..16 frees for the long clip. This two-move chain works
    # where no single move does, and each move lands in a then-free block.
    arena = BuddyArena.restore(5, 4, {
        "C1": Allocation(0, 2, 16),
        "C2": Allocation(6, 0, 4),
        "C3": Allocation(7, 0, 4),
        "C4": Allocation(12, 2, 16),
        "C5": Allocation(16, 0, 4),
        "C6": Allocation(17, 0, 4),
        "C7": Allocation(19, 0, 4),
        "C8": Allocation(22, 1, 8),
        "C9": Allocation(24, 0, 4),
        "C10": Allocation(25, 0, 4),
        "C11": Allocation(26, 0, 4),
        "C12": Allocation(27, 0, 4),
        "C13": Allocation(28, 1, 8),
        "C14": Allocation(31, 0, 4),
    })
    validate(arena)
    assert fresh_block(arena, 8) is None
    proposal = plan(arena, "LONG", 32)
    assert proposal.status == "recoverable"
    assert len(proposal.moves) == 2
    first, second = proposal.moves
    # The second destination was not free until the first move happened.
    assert not arena.region_free(second.to_start, 1 << second.order)
    step = arena.copy()
    for move in proposal.moves:
        assert step.region_free(move.to_start, 1 << move.order)
        step.relocate(move.clip_id, move.to_start)
    assert fresh_block(step, 8) is not None
    result = run(arena, Relocate(action="relocate", clip_id="LONG", mib=32))
    assert result["status"] == "allocated"
    validate(arena)


def test_fewer_moved_pages_wins_over_fewer_moves():
    # A two-move plan moving 2-page neighbours must beat a one-move plan that
    # moves a 4-page clip, because the rule ranks cumulative moved pages first.
    # 16 pages. 0..4 and 12..16 are free; C1 (order 2, 4 pages) sits at 4..8,
    # C2/C3 (1 page each) at 8..10, 10..12 free. A 32 MiB long clip needs 8 pages.
    # Moving just C1 (4 pages) frees 0..8 in one move; moving C2 and C3 (1 page
    # each, two moves) frees 8..16 for only 2 pages. Pages are ranked first, so
    # the two-move, 2-page plan must win.
    arena = BuddyArena.restore(4, 4, {
        "C1": Allocation(4, 2, 16),
        "C2": Allocation(8, 0, 4),
        "C3": Allocation(9, 0, 4),
    })
    validate(arena)
    proposal = plan(arena, "LONG", 32)
    assert proposal.status == "recoverable"
    assert proposal.moved_pages == 2 and len(proposal.moves) == 2
    assert {move.clip_id for move in proposal.moves} == {"C2", "C3"}


def _mysql_url():
    import os
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        return None
    try:
        from sqlalchemy import create_engine, text
        engine = create_engine(url)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return url
    except Exception:
        return None


@pytest.mark.skipif(_mysql_url() is None, reason="no TEST_DATABASE_URL for integration")
def test_engine_relocation_and_interruption():
    from sqlalchemy import create_engine
    from src.domain import engine as engine_module

    engine = create_engine(_mysql_url())
    payload = Payload.model_validate({"arena_order": 3, "chunk_mib": 4, "actions": [
        {"action": "import", "clip_id": "SUN-A", "mib": 7},
        {"action": "import", "clip_id": "SUN-B", "mib": 8},
        {"action": "import", "clip_id": "MOON-C", "mib": 7},
        {"action": "import", "clip_id": "MOON-D", "mib": 8},
        {"action": "discard", "clip_id": "SUN-A"},
        {"action": "discard", "clip_id": "MOON-C"},
        {"action": "relocate", "clip_id": "METEOR", "mib": 13},
    ]})
    evidence = engine_module.compute(payload, engine)
    assert evidence["relocations"][0]["step"] == 7
    assert evidence["relocations"][0]["status"] == "allocated"
    assert evidence["relocations"][0]["moves_used"] == 1
    assert evidence["final_map"] == [
        {"start": 0, "end": 4, "owner": "METEOR"},
        {"start": 4, "end": 6, "owner": "SUN-B"},
        {"start": 6, "end": 8, "owner": "MOON-D"},
    ]
