"""Projects in the store (schema 9): the project a post names is made at post time.

Every function takes the store's connection and runs inside the caller's
transaction; none commits. The store's RLock already serialises writers, and the
alias primary key is the second guard.
"""
import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from mailbox.project_keys import base_slug, name_key, shorten

logger = logging.getLogger("mailbox")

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


def _free_id(key: str, taken: Callable[[str], bool]) -> str:
    base = base_slug(key)
    candidate, n = base, 1
    while taken(candidate):
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def allocate_id(conn: sqlite3.Connection, key: str) -> str:
    """The base slug of a folded name, or the first of `-2`, `-3`… no project holds."""
    return _free_id(key, lambda candidate: conn.execute(
        "SELECT 1 FROM projects WHERE id = ?", (candidate,)).fetchone() is not None)


def _insert(conn: sqlite3.Connection, project_id: str, key: str, name: str, first_name: str, now: str) -> None:
    """A new project at revision 1 (`name` already shortened), and its alias. No bump, no commit."""
    conn.execute(
        """INSERT INTO projects (id, name, first_name, merged_into, revision, created, updated)
           VALUES (?, ?, ?, NULL, 1, ?, ?)""",
        (project_id, name, first_name, now, now),
    )
    conn.execute("INSERT INTO project_aliases (alias_key, project_id) VALUES (?, ?)", (key, project_id))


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
        _insert(conn, project_id, key, shorten(raw), raw, now)
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK TO project_ensure")
        conn.execute("RELEASE project_ensure")
        found = _alias(conn, key)
        if found is None:
            # Only a clash on projects.id gets here, which the store lock prevents.
            raise
        return found
    conn.execute("RELEASE project_ensure")
    bump(conn)
    return project_id


@dataclass
class Planned:
    """A project the backfill would make: its folded name, id, shown name and
    first_name, and every spelling with its count (the shown one first)."""
    key: str
    id: str
    name: str
    first_name: str
    spellings: list[tuple[str, int]]


_OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def _when(created: Optional[str]) -> datetime:
    """A row's created time as an aware datetime; an unreadable one sorts oldest
    (logged, never fatal: the start goes on)."""
    try:
        value = datetime.fromisoformat(created or "")
    except (TypeError, ValueError):
        logger.warning("[mailbox] projects: a posted name has an unreadable time")
        return _OLDEST
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def plan(rows: Iterable[tuple[Optional[str], str]], existing: Mapping[str, str], taken: set[str]) -> list[Planned]:
    """The projects to make for (raw_name, created_iso) rows: one per folded name with
    no alias in `existing`, oldest first, so the older name keeps the bare key. The
    shown spelling has the most rows; on a tie, the one whose latest row is newest.
    Ids are allocated against `taken` and against each other. No database access."""
    groups: dict[str, dict[str, list]] = {}  # key -> spelling -> [count, latest]
    earliest: dict[str, datetime] = {}
    for raw, created in rows:
        if raw is None:
            continue
        key = name_key(raw)
        if key == "" or key in existing:
            continue
        when = _when(created)
        spelling = groups.setdefault(key, {}).setdefault(raw, [0, when])
        spelling[0] += 1
        spelling[1] = max(spelling[1], when)
        earliest[key] = min(earliest.get(key, when), when)
    used = set(taken)
    planned = []
    for key in sorted(groups, key=lambda k: (earliest[k], k)):
        ranked = sorted(groups[key].items(), key=lambda item: (-item[1][0], -item[1][1].timestamp(), item[0]))
        shown = ranked[0][0]
        project_id = _free_id(key, used.__contains__)
        used.add(project_id)
        planned.append(Planned(key=key, id=project_id, name=shorten(shown), first_name=shown,
                               spellings=[(raw, stats[0]) for raw, stats in ranked]))
    return planned


def backfill(conn: sqlite3.Connection) -> int:
    """Make the project for every name in items and posts that has no alias yet, and
    bump the revision once if any was made. Runs inside the caller's transaction."""
    rows = list(conn.execute("SELECT project_id, created FROM items").fetchall())
    for project, created_at in conn.execute("SELECT project, created_at FROM posts"):
        try:
            created = datetime.fromtimestamp(created_at, timezone.utc).isoformat(timespec="seconds")
        except (TypeError, ValueError, OverflowError, OSError):
            created = None
        rows.append((project, created))
    existing = dict(conn.execute("SELECT alias_key, project_id FROM project_aliases").fetchall())
    taken = {row[0] for row in conn.execute("SELECT id FROM projects")}
    made = plan(rows, existing, taken)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for project in made:
        _insert(conn, project.id, project.key, project.name, project.first_name, now)
    if made:
        bump(conn)
        logger.info("[mailbox] migrate: made %d projects from posted names", len(made))
    return len(made)
