"""Projects in the store (schema 9): the project a post names is made at post time.

Every function takes the store's connection and runs inside the caller's
transaction; none commits. The store's RLock already serialises writers, and the
alias primary key is the second guard.
"""
import sqlite3
from typing import Optional

from mailbox.project_keys import base_slug, name_key, shorten

REVISION_KEY = "projects_revision"


def revision(conn: sqlite3.Connection) -> int:
    """The projects revision: 0 until the first project is made."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (REVISION_KEY,)).fetchone()
    return int(row[0]) if row else 0


def bump(conn: sqlite3.Connection) -> int:
    """Raise the projects revision by one and return it."""
    value = revision(conn) + 1
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (REVISION_KEY, str(value)))
    return value


def allocate_id(conn: sqlite3.Connection, key: str) -> str:
    """The base slug of a folded name, or the first of `-2`, `-3`… no project holds."""
    base = base_slug(key)
    candidate, n = base, 1
    while conn.execute("SELECT 1 FROM projects WHERE id = ?", (candidate,)).fetchone():
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def _alias(conn: sqlite3.Connection, key: str) -> Optional[str]:
    row = conn.execute("SELECT project_id FROM project_aliases WHERE alias_key = ?", (key,)).fetchone()
    return row[0] if row else None


def ensure(conn: sqlite3.Connection, raw: Optional[str], now: str) -> Optional[str]:
    """The id of the project `raw` names, made (with its alias) when no alias has its
    folded name. None for None or a name that folds to nothing. No commit."""
    if raw is None:
        return None
    key = name_key(raw)
    if key == "":
        return None
    found = _alias(conn, key)
    if found is not None:
        return found
    project_id = allocate_id(conn, key)
    conn.execute("SAVEPOINT project_ensure")
    try:
        conn.execute(
            """INSERT INTO projects (id, name, first_name, merged_into, revision, created, updated)
               VALUES (?, ?, ?, NULL, 1, ?, ?)""",
            (project_id, shorten(raw), raw, now, now),
        )
        conn.execute("INSERT INTO project_aliases (alias_key, project_id) VALUES (?, ?)", (key, project_id))
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK TO project_ensure")
        conn.execute("RELEASE project_ensure")
        found = _alias(conn, key)
        if found is None:
            raise
        return found
    conn.execute("RELEASE project_ensure")
    bump(conn)
    return project_id
