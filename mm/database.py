"""Opening a twin's database, and the one way to change it.

Connections run in autocommit mode, and every write goes through `transaction`. The outermost
call is a single IMMEDIATE transaction and calls inside it become savepoints, so an operation
built from smaller ones (an update that appends several days and then takes in purchase orders)
lands whole or not at all.

The file is in WAL mode, so the MCP server, the dashboard and a scheduled update can use the same
twin at once: readers see the last committed state while a writer works, and a second writer
waits up to `BUSY_MS` for the first to finish.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Bumped whenever the schema changes in a way an older twin cannot be read with. There are no
# migrations: a twin is derived from its source, so an old one is rebuilt.
SCHEMA_VERSION = 2
BUSY_MS = 10_000


class SchemaMismatch(RuntimeError):
    pass


def connect(path: Path | str, *, readonly: bool = False, new: bool = False) -> sqlite3.Connection:
    """Open a twin. `new` skips the version check, for the build that is about to create one."""
    if readonly:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None)
    else:
        db = sqlite3.connect(path, isolation_level=None)
    db.execute(f"PRAGMA busy_timeout = {BUSY_MS}")
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA synchronous = NORMAL")
    if not new and (found := db.execute("PRAGMA user_version").fetchone()[0]) != SCHEMA_VERSION:
        db.close()
        raise SchemaMismatch(
            f"{path} has schema version {found}, this code reads version {SCHEMA_VERSION}; rebuild it with `mm build`"
        )
    return db


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run the block as one unit. Nested blocks roll back on their own without ending the outer one."""
    if db.in_transaction:
        db.execute("SAVEPOINT nested")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK TO nested")
            db.execute("RELEASE nested")
            raise
        db.execute("RELEASE nested")
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")
