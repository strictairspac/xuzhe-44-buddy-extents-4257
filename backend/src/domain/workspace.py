from contextlib import contextmanager

from sqlalchemy import Connection, text

from .mapping import Extent


@contextmanager
def storage(connection: Connection, page_count: int):
    definitions = {
        "archive_pages": "page_id SMALLINT PRIMARY KEY",
        "archive_extents": """
            extent_start SMALLINT PRIMARY KEY,
            extent_end SMALLINT NOT NULL,
            clip_id VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin
        """,
    }
    created = []
    try:
        for table, schema in definitions.items():
            connection.execute(text(f"CREATE TEMPORARY TABLE {table} ({schema}) ENGINE=InnoDB"))
            created.append(table)
        connection.execute(text("INSERT INTO archive_pages VALUES (:page_id)"),
                           [{"page_id": page} for page in range(page_count)])
        yield
    finally:
        for table in reversed(created):
            try:
                connection.execute(text(f"DROP TEMPORARY TABLE IF EXISTS {table}"))
            except Exception:
                connection.invalidate()
                raise


def install_extents(connection: Connection, extents: list[Extent]) -> None:
    connection.execute(text("DELETE FROM archive_extents"))
    connection.execute(text("""
        INSERT INTO archive_extents (extent_start, extent_end, clip_id) VALUES (:start, :end, :owner)
    """), [{"start": row.start, "end": row.end, "owner": row.owner} for row in extents])
