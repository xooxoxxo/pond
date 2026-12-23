"""Projects in the store (schema 9): the project a post names is made at post time.

Every function takes the store's connection and runs inside the caller's
transaction; none commits. The store's RLock already serialises writers, and the
alias primary key is the second guard.
"""
import logging
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from mailbox.project_keys import SUGGEST_MIN, base_slug, name_key, prefix_fold, shorten, similar, skeleton
from mailbox.revisions import check_note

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


def _insert(conn: sqlite3.Connection, project_id: str, key: str, name: str, first_name: str, now: str,
            short_key: Optional[str] = None) -> None:
    """A new project at revision 1 (`name` already shortened), and its alias; also
    `short_key` (the shown name's fold, already checked free) when given. No bump, no commit."""
    conn.execute(
        """INSERT INTO projects (id, name, first_name, merged_into, revision, created, updated)
           VALUES (?, ?, ?, NULL, 1, ?, ?)""",
        (project_id, name, first_name, now, now),
    )
    conn.execute("INSERT INTO project_aliases (alias_key, project_id) VALUES (?, ?)", (key, project_id))
    if short_key is not None:
        conn.execute("INSERT INTO project_aliases (alias_key, project_id) VALUES (?, ?)", (short_key, project_id))


def _short_key(key: str, name: str) -> Optional[str]:
    """The fold of the shown name `name` when it differs from `key` (a name of more than
    one line, or one cut short), else None. That fold becomes an alias too when it is
    free, so a later post of the shown name joins this project rather than making a
    second one shown the same."""
    short = name_key(name)
    return short if short not in ("", key) else None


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
    name = shorten(raw)
    short_key = _short_key(key, name)
    if short_key is not None and _alias(conn, short_key) is not None:
        short_key = None  # taken: the two projects show up as a suggestion
    conn.execute("SAVEPOINT project_ensure")
    try:
        _insert(conn, project_id, key, name, raw, now, short_key)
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
    first_name, and every spelling with its count (the shown one first). `short_key`
    is the shown name's fold when it differs from `key` and is free, else None."""
    key: str
    id: str
    name: str
    first_name: str
    spellings: list[tuple[str, int]]
    short_key: Optional[str] = None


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
    Ids are allocated against `taken` and against each other. A shown name's fold
    (`short_key`) is free when no alias in `existing`, no planned project's folded name
    and no older planned project's `short_key` has it. No database access."""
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
    claimed = set(existing) | set(groups)
    planned = []
    for key in sorted(groups, key=lambda k: (earliest[k], k)):
        ranked = sorted(groups[key].items(), key=lambda item: (-item[1][0], -item[1][1].timestamp(), item[0]))
        shown = ranked[0][0]
        project_id = _free_id(key, used.__contains__)
        used.add(project_id)
        name = shorten(shown)
        short_key = _short_key(key, name)
        if short_key in claimed:
            short_key = None  # taken: the two projects show up as a suggestion
        elif short_key is not None:
            claimed.add(short_key)
        planned.append(Planned(key=key, id=project_id, name=name, first_name=shown,
                               spellings=[(raw, stats[0]) for raw, stats in ranked], short_key=short_key))
    return planned


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def gather_rows(conn: sqlite3.Connection) -> list[tuple[Optional[str], Optional[str]]]:
    """Every posted name as (raw_name, created_iso): the asks' and, when the database
    has a `posts` table (schema 8 on), the board posts' (their float times as ISO)."""
    rows = list(conn.execute("SELECT project_id, created FROM items").fetchall())
    if not _has_table(conn, "posts"):
        return rows
    for project, created_at in conn.execute("SELECT project, created_at FROM posts"):
        try:
            created = datetime.fromtimestamp(created_at, timezone.utc).isoformat(timespec="seconds")
        except (TypeError, ValueError, OverflowError, OSError):
            created = None
        rows.append((project, created))
    return rows


def backfill(conn: sqlite3.Connection) -> int:
    """Make the project for every name in items and posts that has no alias yet, and
    bump the revision once if any was made. Runs inside the caller's transaction."""
    rows = gather_rows(conn)
    existing = dict(conn.execute("SELECT alias_key, project_id FROM project_aliases").fetchall())
    taken = {row[0] for row in conn.execute("SELECT id FROM projects")}
    made = plan(rows, existing, taken)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for project in made:
        _insert(conn, project.id, project.key, project.name, project.first_name, now, project.short_key)
    if made:
        bump(conn)
        logger.info("[mailbox] migrate: made %d projects from posted names", len(made))
    return len(made)


PRINT_MAX = 120


def printable(name: str) -> str:
    """A stored name safe for a terminal: every character that is not printable
    shown as its escape (`\\x1b`, `\\n`), cut at PRINT_MAX characters with "…".
    Names posted before schema 9 were never checked, so they may hold anything."""
    text = "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in name)
    return text if len(text) <= PRINT_MAX else text[:PRINT_MAX - 1] + "…"


def rehearse(conn: sqlite3.Connection) -> list[str]:
    """What the backfill would do, as the lines `admin projects rehearse` prints. Only
    reads: on a schema 9 database the stored projects count too, and their joins are
    the spellings posted under each one's aliases."""
    rows = gather_rows(conn)
    stored = _has_table(conn, "projects")
    existing: dict[str, str] = {}
    taken: set[str] = set()
    shown: list[tuple[str, str]] = []  # (id, name) of every project after the update
    joined: list[tuple[str, str, list[tuple[str, int]]]] = []
    not_same: set[tuple[str, str]] = set()
    if stored:
        existing = dict(conn.execute("SELECT alias_key, project_id FROM project_aliases").fetchall())
        taken = {row[0] for row in conn.execute("SELECT id FROM projects")}
        not_same = set(conn.execute("SELECT a, b FROM project_not_same").fetchall())
        idx = index(conn)
        shown = conn.execute("SELECT id, name FROM projects WHERE merged_into IS NULL ORDER BY id").fetchall()
        counts: dict[str, dict[str, int]] = {}
        for raw, _ in rows:
            if raw is None or name_key(raw) not in existing:
                continue
            spelled = counts.setdefault(idx.project_id(raw), {})
            spelled[raw] = spelled.get(raw, 0) + 1
        for project_id in sorted(counts):
            if len(counts[project_id]) > 1:
                ranked = sorted(counts[project_id].items(), key=lambda item: (-item[1], item[0]))
                joined.append((project_id, idx.shown(ranked[0][0]), ranked))
    planned = plan(rows, existing, taken)
    shown += [(project.id, project.name) for project in planned]
    joined += [(p.id, p.name, p.spellings) for p in planned if len(p.spellings) > 1]
    joined.sort(key=lambda entry: entry[0])
    names = {raw for raw, _ in rows if raw is not None and name_key(raw) != ""}

    def quoted(spellings: list[tuple[str, int]]) -> str:
        return ", ".join(f'"{printable(raw)}" ({count})' for raw, count in spellings)

    lines = [f"Names: {len(names)}. Projects after the update: {len(shown)}.", "Joined:"]
    lines += [f'  {pid}: shown "{printable(name)}"; from {quoted(spellings)}' for pid, name, spellings in joined] or ["  none"]
    lines.append("Shortened:")
    lines += [f'  {p.id}: shown "{printable(p.name)}"' for p in sorted(planned, key=lambda p: p.id)
              if p.name != p.first_name] or ["  none"]
    lines.append("Suggested, never automatic:")
    suggested = []
    for i, (a_id, a) in enumerate(shown):
        for b_id, b in shown[i + 1:]:
            if tuple(sorted((a_id, b_id))) in not_same:
                continue
            reason = similar(a, b)
            if reason is not None:
                first, second = sorted((a, b), key=lambda name: (len(name), name))
                suggested.append(f'  "{printable(first)}" and "{printable(second)}" ({reason})')
    lines += sorted(suggested) or ["  none"]
    return lines


class Index:
    """Every project, alias and moved ask, read once (`index(conn)`), to answer
    which project an ask or a post is in now. Built per request; never cached
    across a write."""

    def __init__(self, rows: Iterable[tuple[str, str, str, Optional[str]]], aliases: Mapping[str, str],
                 moved: Mapping[str, str], revision: int,
                 spellings: Optional[Callable[[], Iterable[Optional[str]]]] = None):
        self._projects = {pid: (name, first_name, merged_into) for pid, name, first_name, merged_into in rows}
        self._aliases = dict(aliases)
        self._moved = dict(moved)
        self.revision = revision
        self._spellings = spellings
        self._names: Optional[dict[str, set[str]]] = None
        self._warned = False
        # A project's name now, folded: the board filter finds a renamed project by it.
        self._by_name: dict[str, str] = {}
        for pid, (name, _, _) in self._projects.items():
            self._by_name.setdefault(name_key(name), pid)

    def _root(self, project_id: str) -> str:
        """Follow `merged_into` to the project that is not merged (a loop stops where it closes)."""
        seen = {project_id}
        while True:
            merged_into = self._projects[project_id][2]
            if merged_into is None or merged_into not in self._projects or merged_into in seen:
                return project_id
            seen.add(merged_into)
            project_id = merged_into

    def _home(self, posted: Optional[str], item_id: Optional[str]) -> Optional[str]:
        """The project the ask is in before merges: its moved row, else its posted name's alias."""
        if item_id is not None and self._moved.get(item_id) in self._projects:
            return self._moved[item_id]
        if posted is None:
            return None
        found = self._aliases.get(name_key(posted))
        return found if found in self._projects else None

    def home(self, posted: Optional[str]) -> Optional[str]:
        """The project the posted name's alias belongs to (no moved row, no merge followed), or None."""
        return self._home(posted, None)

    def root(self, project_id: str) -> str:
        """The project `project_id` is merged into at the end of its chain (itself when not merged)."""
        return self._root(project_id)

    def _unknown(self, posted: Optional[str]) -> Optional[str]:
        """The folded name of a posted name no alias knows (only mid-rollback), else None."""
        if posted is None:
            return None
        key = name_key(posted)
        if key == "":
            return None
        if not self._warned:
            self._warned = True
            logger.warning("[mailbox] projects: a posted name has no project; answering with it as posted")
        return key

    def ref(self, item_id: Optional[str], posted: Optional[str]) -> Optional[dict]:
        """{"id", "name", "firstName", "home"} for an ask, or None when it names no project."""
        home = self._home(posted, item_id)
        if home is None:
            key = self._unknown(posted)
            if key is None:
                return None
            # The fallback id is the fold's base slug, which can equal a real project's id
            # (posted "Café" when "Cafe" holds "cafe"). That happens only when an older
            # Pond wrote the ask while this one ran, after the backfill. Acceptable: the
            # ask still answers with its own posted name, and the next start's backfill
            # gives the fold its own project and alias, so the overlap is short-lived.
            return {"id": base_slug(key), "name": posted, "firstName": posted, "home": posted}
        root = self._root(home)
        name, first_name, _ = self._projects[root]
        return {"id": root, "name": name, "firstName": first_name, "home": self._projects[home][1]}

    def shown(self, posted: Optional[str], item_id: Optional[str] = None) -> Optional[str]:
        """The name shown now: the root project's name, or the posted name when none is known."""
        home = self._home(posted, item_id)
        return posted if home is None else self._projects[self._root(home)][0]

    def project_id(self, posted: Optional[str], item_id: Optional[str] = None) -> Optional[str]:
        """The root project's id (the fallback slug for an unknown fold; None for no project)."""
        home = self._home(posted, item_id)
        if home is not None:
            return self._root(home)
        if posted is None or name_key(posted) == "":
            return None
        return base_slug(name_key(posted))  # may equal a real id; see the comment in `ref`

    def known(self, text: Optional[str]) -> Optional[str]:
        """The root id a filter names: a posted name's alias, else a project's name now. None if neither."""
        home = self._home(text, None)
        if home is not None:
            return self._root(home)
        if text is None:
            return None
        found = self._by_name.get(name_key(text))
        return None if found is None else self._root(found)

    def names_of(self, project_id: str) -> set[str]:
        """Every spelling posted on the board whose root is `project_id` (read on first call)."""
        if self._names is None:
            self._names = {}
            for raw in (self._spellings() if self._spellings else ()):
                if raw is None:
                    continue
                home = self._home(raw, None)
                if home is not None:
                    self._names.setdefault(self._root(home), set()).add(raw)
        return set(self._names.get(project_id, ()))


def index(conn: sqlite3.Connection, lock: Optional[AbstractContextManager] = None) -> Index:
    """An Index of every project, alias and moved ask. `names_of` reads the posted
    board spellings from `conn` on first use, under `lock` when one is given (else
    the caller must still hold the lock it built the index under)."""
    def spellings() -> list[Optional[str]]:
        with lock if lock is not None else nullcontext():
            return [row[0] for row in conn.execute("SELECT DISTINCT project FROM posts")]

    with lock if lock is not None else nullcontext():
        return Index(
            conn.execute("SELECT id, name, first_name, merged_into FROM projects").fetchall(),
            dict(conn.execute("SELECT alias_key, project_id FROM project_aliases").fetchall()),
            dict(conn.execute("SELECT item_id, project_id FROM ask_project").fetchall()),
            revision(conn),
            spellings=spellings,
        )


# --- owner routes: list, rename, not the same ---

NAME_LIMIT = 60


class ProjectError(Exception):
    """An owner route's refusal: the HTTP status and the JSON body to answer with."""

    def __init__(self, status: int, body: dict):
        super().__init__(body.get("error"))
        self.status = status
        self.body = body


def _not_found() -> ProjectError:
    return ProjectError(404, {"error": "not found"})


def _changed(conn: sqlite3.Connection) -> ProjectError:
    return ProjectError(409, {"error": "project changed", "projects": listing(conn)})


def listing(conn: sqlite3.Connection) -> dict:
    """GET /projects: the revision, every project (merged ones too) by id with its
    aliases and the open asks whose root it is, and the suggestions."""
    idx = index(conn)
    aliases: dict[str, list[str]] = {}
    for key, project_id in conn.execute("SELECT alias_key, project_id FROM project_aliases ORDER BY alias_key"):
        aliases.setdefault(project_id, []).append(key)
    open_asks: dict[str, int] = {}
    for item_id, posted in conn.execute("SELECT id, project_id FROM items WHERE status = 'open'"):
        root = idx.project_id(posted, item_id)
        if root is not None:
            open_asks[root] = open_asks.get(root, 0) + 1
    rows = conn.execute(
        "SELECT id, name, first_name, merged_into, revision FROM projects ORDER BY id").fetchall()
    active = [(pid, name) for pid, name, _, merged_into, _ in rows if merged_into is None]
    return {
        "revision": idx.revision,
        "projects": [{"id": pid, "name": name, "firstName": first_name, "mergedInto": merged_into,
                      "revision": rev, "aliases": aliases.get(pid, []),
                      "open": 0 if merged_into is not None else open_asks.get(pid, 0)}
                     for pid, name, first_name, merged_into, rev in rows],
        "suggestions": suggestions(conn, active),
    }


SUGGESTIONS_MAX = 100
GROUP_MAX = 50           # ids (lowest first) a skeleton group pairs up
PREFIX_MAX = 50          # names a folded name is checked against, forward in sorted order
CANDIDATES_MAX = 20_000  # candidate pairs one listing examines


def candidate_pairs(active: list[tuple[str, str]]) -> Iterator[tuple[str, str]]:
    """Pairs of ids in `active` ((id, name)) that `similar` could join, as (lower id,
    higher id), without comparing all pairs; a pair may come twice. "alike" needs the
    same skeleton of at least SUGGEST_MIN letters or digits, so only the first
    GROUP_MAX ids of one skeleton group pair up. "prefix" needs the shorter name's
    skeleton to have SUGGEST_MIN and its fold to start the other's; in sorted order
    every fold it starts follows it in one run, of which PREFIX_MAX are taken. The
    bounds change nothing for names a person picks; they cap what a flood costs."""
    def pair(a_id: str, b_id: str) -> tuple[str, str]:
        return (a_id, b_id) if a_id < b_id else (b_id, a_id)

    skeletons = {pid: skeleton(name) for pid, name in active}
    groups: dict[str, list[str]] = {}
    for pid, _ in active:
        if len(skeletons[pid]) >= SUGGEST_MIN:
            groups.setdefault(skeletons[pid], []).append(pid)
    for ids in groups.values():
        ids = sorted(ids)[:GROUP_MAX]
        for i, a_id in enumerate(ids):
            for b_id in ids[i + 1:]:
                yield a_id, b_id
    folds = sorted((prefix_fold(name), pid) for pid, name in active)
    for i, (fold, a_id) in enumerate(folds):
        if len(skeletons[a_id]) < SUGGEST_MIN:
            continue
        for other, b_id in folds[i + 1:i + 1 + PREFIX_MAX]:
            if not other.startswith(fold):
                break
            if b_id != a_id:
                yield pair(a_id, b_id)


def suggestions(conn: sqlite3.Connection, active: list[tuple[str, str]]) -> list[dict]:
    """Pairs of projects that are not merged (`active`, (id, name)) whose names look
    alike (`similar`) and that the owner has not marked as not the same:
    {"projects": [lower id, higher id], "reason": "prefix" | "alike"}, sorted by pair,
    at most SUGGESTIONS_MAX. At most CANDIDATES_MAX candidates from `candidate_pairs`
    are examined, so a listing stays near-linear however many names agents post.
    The bound is shared by both passes, skeleton groups first: a flood of large
    skeleton groups can use it up before any prefix pair is examined. Every
    suggestion returned is still correct, but some may then be missing."""
    names = dict(active)
    not_same = set(conn.execute("SELECT a, b FROM project_not_same").fetchall())
    seen: set[tuple[str, str]] = set()
    found = []
    for examined, candidate in enumerate(candidate_pairs(active)):
        if examined == CANDIDATES_MAX:
            break
        if candidate in seen or candidate in not_same:
            continue
        seen.add(candidate)
        reason = similar(names[candidate[0]], names[candidate[1]])
        if reason is not None:
            found.append({"projects": list(candidate), "reason": reason})
    found.sort(key=lambda suggestion: suggestion["projects"])
    return found[:SUGGESTIONS_MAX]


def patch_request(body: Mapping) -> tuple[int, str, str]:
    """PATCH /projects/{id}'s body, exactly {"revision", "name"} or {"revision",
    "notSame"}, as (revision, "name" | "notSame", value). The name itself is
    checked by `rename`. 400 invalid request otherwise."""
    details = []
    members = set(body)
    if members not in ({"revision", "name"}, {"revision", "notSame"}):
        details.append('body: exactly "revision" and one of "name" or "notSame"')
    if type(body.get("revision")) is not int:
        details.append("revision: must be an integer")
    if "notSame" in body and not (isinstance(body["notSame"], str) and body["notSame"]):
        details.append("notSame: must be a project id")
    if details:
        raise ProjectError(400, {"error": "invalid request", "details": details})
    member = "name" if "name" in body else "notSame"
    return body["revision"], member, body[member]


def _row(conn: sqlite3.Connection, project_id: str) -> Optional[tuple[str, Optional[str], int]]:
    """(name, merged_into, revision) of a project, or None."""
    return conn.execute("SELECT name, merged_into, revision FROM projects WHERE id = ?", (project_id,)).fetchone()


def _touch(conn: sqlite3.Connection, project_id: str, now: str) -> None:
    conn.execute("UPDATE projects SET revision = revision + 1, updated = ? WHERE id = ?", (now, project_id))


def _log(conn: sqlite3.Connection, kind: str, project_id: str, *, other_id: Optional[str] = None,
         item_id: Optional[str] = None, old: Optional[str] = None, new: Optional[str] = None,
         device: Optional[str], now: str) -> None:
    conn.execute(
        "INSERT INTO project_log (kind, project_id, other_id, item_id, old, new, at, device) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, project_id, other_id, item_id, old, new, now, device))


def rename(conn: sqlite3.Connection, project_id: str, revision: int, name: str, device: Optional[str],
           now: str) -> None:
    """Give a project that is not merged a new name. The same name again changes
    nothing; a name whose alias belongs to another tree is in use; a new folded
    name becomes an alias. Spaces around the name are trimmed first, so the
    current name with spaces around it is the same name. Runs inside the
    caller's transaction."""
    row = _row(conn, project_id)
    if row is None:
        raise _not_found()
    if isinstance(name, str):
        name = name.strip()
    details = check_note("name", name, NAME_LIMIT)
    if details:
        raise ProjectError(400, {"error": "invalid name", "details": details})
    current, merged_into, project_revision = row
    if merged_into is not None:
        raise _changed(conn)
    key = name_key(name)
    owner = _alias(conn, key)
    if owner is not None:
        idx = index(conn)
        if idx.root(owner) != project_id:
            raise ProjectError(409, {"error": "name in use", "project": idx.root(owner)})
    if name == current:
        return
    if revision != project_revision:
        raise _changed(conn)
    conn.execute("UPDATE projects SET name = ? WHERE id = ?", (name, project_id))
    _touch(conn, project_id, now)
    if owner is None:
        conn.execute("INSERT INTO project_aliases (alias_key, project_id) VALUES (?, ?)", (key, project_id))
    bump(conn)
    _log(conn, "rename", project_id, old=current, new=name, device=device, now=now)


def not_same(conn: sqlite3.Connection, project_id: str, revision: int, other_id: str, device: Optional[str],
             now: str) -> None:
    """Record that two projects are not the same, so they are never suggested
    together. The pair again changes nothing. Runs inside the caller's transaction."""
    row = _row(conn, project_id)
    if row is None or _row(conn, other_id) is None:
        raise _not_found()
    if other_id == project_id:
        raise ProjectError(400, {"error": "invalid request", "details": ["notSame: must be another project"]})
    a, b = sorted((project_id, other_id))
    if conn.execute("SELECT 1 FROM project_not_same WHERE a = ? AND b = ?", (a, b)).fetchone():
        return
    if revision != row[2]:
        raise _changed(conn)
    conn.execute("INSERT INTO project_not_same (a, b, at) VALUES (?, ?, ?)", (a, b, now))
    _touch(conn, project_id, now)
    _touch(conn, other_id, now)
    bump(conn)
    _log(conn, "not-same", project_id, other_id=other_id, device=device, now=now)


def _invalid(*details: str) -> ProjectError:
    return ProjectError(400, {"error": "invalid request", "details": list(details)})


def merge_request(body: Mapping) -> tuple[int, str]:
    """POST /projects/{id}/merge's body, exactly {"revision", "into"}, as
    (revision, into). 400 invalid request otherwise."""
    details = []
    if set(body) != {"revision", "into"}:
        details.append('body: exactly "revision" and "into"')
    if type(body.get("revision")) is not int:
        details.append("revision: must be an integer")
    if not (isinstance(body.get("into"), str) and body["into"]):
        details.append("into: must be a project id")
    if details:
        raise _invalid(*details)
    return body["revision"], body["into"]


def unmerge_request(body: Mapping) -> int:
    """POST /projects/{id}/unmerge's body, exactly {"revision"}. 400 invalid request otherwise."""
    details = []
    if set(body) != {"revision"}:
        details.append('body: exactly "revision"')
    if type(body.get("revision")) is not int:
        details.append("revision: must be an integer")
    if details:
        raise _invalid(*details)
    return body["revision"]


def merge(conn: sqlite3.Connection, project_id: str, revision: int, into: str, device: Optional[str],
          now: str) -> None:
    """Fold `project_id` (with anything merged into it) into `into` by setting
    `merged_into` only: no ask, post or moved row is rewritten, so unmerge restores
    everything. Both must be roots, but `project_id` may have merged projects of
    its own, so chains can be two or more levels deep. The same merge again
    changes nothing. Runs inside the caller's transaction."""
    row, kept = _row(conn, project_id), _row(conn, into)
    if row is None or kept is None:
        raise _not_found()
    if into == project_id:
        raise _invalid("into: must be another project")
    _, merged_into, project_revision = row
    if merged_into == into:
        return
    if merged_into is not None or kept[1] is not None:
        raise _changed(conn)
    if revision != project_revision:
        raise _changed(conn)
    conn.execute("UPDATE projects SET merged_into = ? WHERE id = ?", (into, project_id))
    _touch(conn, project_id, now)
    _touch(conn, into, now)
    bump(conn)
    _log(conn, "merge", project_id, other_id=into, old=kept[0], device=device, now=now)


def _in_tree(conn: sqlite3.Connection, project_id: str, top: str) -> bool:
    """Whether `top` is `project_id` or on its `merged_into` chain, as the table stands now."""
    merged = dict(conn.execute("SELECT id, merged_into FROM projects").fetchall())
    seen: set[str] = set()
    while project_id is not None and project_id not in seen:
        if project_id == top:
            return True
        seen.add(project_id)
        project_id = merged.get(project_id)
    return False


def _fits(conn: sqlite3.Connection, name: str, kept_id: str) -> bool:
    """A name the kept project can carry: its fold is no alias, or an alias in the kept tree."""
    owner = _alias(conn, name_key(name))
    return owner is None or _in_tree(conn, owner, kept_id)


def unmerge(conn: sqlite3.Connection, project_id: str, revision: int, device: Optional[str], now: str) -> None:
    """Undo `project_id`'s merge, splitting its whole subtree off the kept project
    (chains can be two or more levels deep: C into B, then B into A; undoing B
    takes C with it). A project not merged changes nothing. When the kept project's
    name now belongs to the split-off tree (renamed to it while merged), it gets
    the first of these whose fold is no alias (one is added) or an alias in its own
    tree: its name at the latest merge, its first name, its id. So every root's
    name folds to an alias of its own tree and no two roots share one. If none of
    the three fits, it keeps its id as its name and a warning is logged. The
    first name's fold is always its own alias, so that needs a first name shown
    shorter than posted ("Café\nmore", shown "Café") whose shown fold another
    tree holds, and an id whose fold differs from the first fold ("cafe-more",
    with the accent dropped, or a suffixed or hashed id) and is also another
    tree's alias (a project posted as "Cafe more", or renamed to it). Runs
    inside the caller's transaction."""
    row = _row(conn, project_id)
    if row is None:
        raise _not_found()
    _, kept_id, project_revision = row
    if kept_id is None:
        return
    if revision != project_revision:
        raise _changed(conn)
    kept_name = _row(conn, kept_id)[0]
    conn.execute("UPDATE projects SET merged_into = NULL WHERE id = ?", (project_id,))
    restored = None
    if not _fits(conn, kept_name, kept_id):
        logged = conn.execute(
            """SELECT old FROM project_log WHERE kind = 'merge' AND project_id = ? AND other_id = ?
               ORDER BY seq DESC LIMIT 1""", (project_id, kept_id)).fetchone()
        first_name = conn.execute("SELECT first_name FROM projects WHERE id = ?", (kept_id,)).fetchone()[0]
        candidates = [logged[0] if logged else None, shorten(first_name), kept_id]
        restored = next((c for c in candidates if c and _fits(conn, c, kept_id)), None)
        if restored is None:
            # Only an id whose fold another tree took gets here; keep it all the same.
            logger.warning("[mailbox] projects: no free name to give back after an unmerge")
            restored = kept_id
        if _alias(conn, name_key(restored)) is None:
            conn.execute("INSERT INTO project_aliases (alias_key, project_id) VALUES (?, ?)",
                         (name_key(restored), kept_id))
        conn.execute("UPDATE projects SET name = ? WHERE id = ?", (restored, kept_id))
    _touch(conn, project_id, now)
    _touch(conn, kept_id, now)
    bump(conn)
    _log(conn, "unmerge", project_id, other_id=kept_id,
         old=kept_name if restored is not None else None, new=restored, device=device, now=now)


# --- moving an open ask ---


def move_request(body: Mapping) -> tuple[str, str]:
    """POST /asks/{id}/move's body, exactly {"from", "to"}, as (from, to). 400
    invalid request otherwise."""
    details = []
    if set(body) != {"from", "to"}:
        details.append('body: exactly "from" and "to"')
    for member in ("from", "to"):
        if not (isinstance(body.get(member), str) and body[member]):
            details.append(f"{member}: must be a project id")
    if details:
        raise _invalid(*details)
    return body["from"], body["to"]


def move(conn: sqlite3.Connection, item_id: str, from_id: str, to_id: str, device: Optional[str],
         now: str) -> Optional[str]:
    """Move an open ask from the project it is in now (`from_id`, its root) to the
    root `to_id`. Returns the `moved` event's text (`to`'s name) for the caller to
    append, or None when the ask is already in `to` (nothing is written). When
    `to` is the posted name's own home (its alias, no merge followed), the moved row
    goes; else it is set, also for a root the home is merged into, so the ask stays
    where the owner put it after an unmerge. Only `ask_project`, the log and the revision change here: the caller
    appends the event and stamps the item. Runs inside the caller's transaction.

    404 unknown ask or `to`; 409 ask is closed; 409 project changed when `to` is
    merged or the ask is no longer in `from_id` (the caller adds the item)."""
    item = conn.execute("SELECT status, project_id FROM items WHERE id = ?", (item_id,)).fetchone()
    target = _row(conn, to_id)
    if item is None or target is None:
        raise _not_found()
    status, posted = item
    if status != "open":
        raise ProjectError(409, {"error": "ask is closed"})
    if target[1] is not None:
        raise _changed(conn)
    idx = index(conn)
    current = idx.project_id(posted, item_id)
    if current == to_id:
        return None
    if current != from_id:
        raise _changed(conn)
    # Only the posted name's own home makes the row needless. A merged root is not
    # enough: undoing that merge would take the ask away from where the owner put it.
    if idx.home(posted) == to_id:
        conn.execute("DELETE FROM ask_project WHERE item_id = ?", (item_id,))
    else:
        conn.execute("""INSERT INTO ask_project (item_id, project_id) VALUES (?, ?)
                        ON CONFLICT(item_id) DO UPDATE SET project_id = excluded.project_id""", (item_id, to_id))
    bump(conn)
    _log(conn, "move", to_id, item_id=item_id, old=from_id, new=to_id, device=device, now=now)
    return target[0]
