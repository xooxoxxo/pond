"""Schema 9's backfill: every name posted before 9 (or by an older Pond since) gets
its project at start, and Pond 1.18.0's code still reads a schema 9 database."""
import json
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from mailbox import migrations, projects
from mailbox.store import Item, Store
from mailbox.tests.test_migrations import OldEvent
from mailbox.tests.test_projects_store import POSTS_1_18

SCHEMA_9_TABLES = ("projects", "project_aliases", "ask_project", "project_log", "project_not_same")
SCHEMA_8_TABLES = ("board_notice_posts", "board_notices", "board_operations", "post_messages", "posts",
                   "board_sessions")


def _at(hour, minute=0):
    return f"2026-12-01T{hour:02d}:{minute:02d}:00+00:00"


def _epoch(hour, minute=0):
    return datetime(2026, 12, 1, hour, minute, tzinfo=timezone.utc).timestamp()


def _insert_item(conn, name, created):
    """An ask written the way Pond 1.18.0 (or older) writes one: no project row."""
    item_id = str(uuid4())
    conn.execute(
        """INSERT INTO items (id, source, title, status, project_id, lane, payload, links, created, updated)
           VALUES (?, 'xo-mailbox', 'An ask', 'open', ?, 'personal', ?, '[]', ?, ?)""",
        (item_id, name, json.dumps({"key": item_id[:16]}), created, created),
    )
    conn.execute("INSERT INTO events (item_id, kind, actor, text, at) VALUES (?, 'posted', 'session', NULL, ?)",
                 (item_id, created))
    return item_id


def _insert_post(conn, name, created_at):
    """A board post as Pond 1.18.0 writes one (foreign keys are off on this connection)."""
    conn.execute(
        """INSERT INTO posts (id, principal_id, session, project, source_json, first_text, reply_json, ask_id,
             urgency, state, revision, turn_seq, created_at, updated_at, archived_at, archive_reason, key_hash)
           VALUES (?, 'agent-1', 'session-1', ?, '{}', 'A note', NULL, NULL, 'normal', 'open', 1, 0, ?, ?,
             NULL, NULL, 'hash')""",
        (str(uuid4()), name, created_at, created_at),
    )


def _schema_db(path, schema, items=(), posts=()):
    """A database as schema `schema` (7 or 8) code left it, holding `items` and `posts`
    as (name, created) pairs."""
    store = Store(path)
    store.open()
    drops = SCHEMA_9_TABLES + (SCHEMA_8_TABLES if schema == 7 else ())
    for table in drops:
        store.conn.execute(f"DROP TABLE {table}")
    store.conn.execute(f"PRAGMA user_version = {schema}")
    store.conn.commit()
    store.close()
    conn = sqlite3.connect(str(path))
    for name, created in items:
        _insert_item(conn, name, created)
    for name, created_at in posts:
        _insert_post(conn, name, created_at)
    conn.commit()
    conn.close()


def _schema_8_db(path, items=(), posts=()):
    _schema_db(path, 8, items, posts)


def _schema_7_db(path, items=()):
    _schema_db(path, 7, items)


def _old(path, schema, items):
    if schema == 7:
        _schema_7_db(path, items)
    else:
        _schema_8_db(path, items)


def _open(path):
    store = Store(path)
    store.open()
    return store


def _projects(conn):
    return conn.execute("SELECT id, name, first_name FROM projects ORDER BY id").fetchall()


def _aliases(conn):
    return conn.execute("SELECT alias_key, project_id FROM project_aliases ORDER BY alias_key").fetchall()


def _dump(conn):
    tables = tuple(conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in SCHEMA_9_TABLES)
    return tables, projects.revision(conn)


SCHEMAS = pytest.mark.parametrize("schema", [7, 8])


@SCHEMAS
def test_joined_names_make_one_project(tmp_path, schema):
    path = tmp_path / "pond.db"
    _old(path, schema, [("Leasekey", _at(9)), ("leasekey", _at(10)), ("Leasekey", _at(11)),
                        ("leasekey", _at(12)), ("Leasekey", _at(8))])
    store = _open(path)
    try:
        assert _projects(store.conn) == [("leasekey", "Leasekey", "Leasekey")]
        assert _aliases(store.conn) == [("leasekey", "leasekey")]
        assert store.conn.execute("PRAGMA user_version").fetchone()[0] == 9
        assert projects.revision(store.conn) == 1
    finally:
        store.close()


@SCHEMAS
def test_a_tie_shows_the_newest_spelling(tmp_path, schema):
    path = tmp_path / "pond.db"
    _old(path, schema, [("Fish Pond", _at(10)), ("fish-pond", _at(11))])
    store = _open(path)
    try:
        assert _projects(store.conn) == [("fish-pond", "fish-pond", "fish-pond")]
    finally:
        store.close()


def test_posts_count_as_asks(tmp_path):
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=[("acme", _at(12))], posts=[("Acme", _epoch(9)), ("Acme", _epoch(10))])
    store = _open(path)
    try:
        assert _projects(store.conn) == [("acme", "Acme", "Acme")]
    finally:
        store.close()


def test_a_post_time_is_compared_as_a_time(tmp_path):
    """A post (epoch) newer than an ask (ISO text) wins a tie."""
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=[("acme", _at(9))], posts=[("Acme", _epoch(10))])
    store = _open(path)
    try:
        assert _projects(store.conn) == [("acme", "Acme", "Acme")]
    finally:
        store.close()


@SCHEMAS
def test_odd_old_names(tmp_path, schema):
    path = tmp_path / "pond.db"
    long = "a" * 200
    _old(path, schema, [(None, _at(9)), ("", _at(9)), ("   ", _at(9)), (long, _at(10)),
                        ("One\nTwo\nThree", _at(11)), ("\U0001f41f", _at(12))])
    store = _open(path)
    try:
        rows = {row[0]: row for row in _projects(store.conn)}
        assert len(rows) == 3
        assert rows["a" * 40] == ("a" * 40, "a" * 59 + "…", long)
        assert rows["one-two-three"] == ("one-two-three", "One", "One\nTwo\nThree")
        fish = [row for row in rows.values() if row[2] == "\U0001f41f"]
        assert len(fish) == 1 and fish[0][0].startswith("project-") and len(fish[0][0]) == len("project-") + 8
        assert "" not in {key for key, _ in _aliases(store.conn)}
    finally:
        store.close()


@SCHEMAS
def test_the_older_name_keeps_the_bare_key(tmp_path, schema):
    path = tmp_path / "pond.db"
    # Rows inserted newest first, so insertion order cannot be what decides.
    _old(path, schema, [("Café", _at(11)), ("Cafe", _at(10))])
    store = _open(path)
    try:
        assert _projects(store.conn) == [("cafe", "Cafe", "Cafe"), ("cafe-2", "Café", "Café")]
        assert _aliases(store.conn) == [("cafe", "cafe"), ("café", "cafe-2")]
    finally:
        store.close()


@SCHEMAS
def test_a_second_start_changes_nothing(tmp_path, schema):
    path = tmp_path / "pond.db"
    _old(path, schema, [("Leasekey", _at(9)), ("Acme", _at(10)), ("Café", _at(11)), ("Cafe", _at(12))])
    store = _open(path)
    before = _dump(store.conn)
    store.close()
    store = _open(path)
    try:
        assert _dump(store.conn) == before
        assert before[1] == 1
    finally:
        store.close()


@SCHEMAS
def test_a_name_posted_by_an_older_pond_gets_its_project_next_start(tmp_path, schema):
    path = tmp_path / "pond.db"
    _old(path, schema, [("Leasekey", _at(9))])
    _open(path).close()
    conn = sqlite3.connect(str(path))
    _insert_item(conn, "New One", _at(13))
    conn.commit()
    conn.close()
    store = _open(path)
    try:
        assert _projects(store.conn) == [("leasekey", "Leasekey", "Leasekey"), ("new-one", "New One", "New One")]
        assert projects.revision(store.conn) == 2
    finally:
        store.close()


@SCHEMAS
def test_schema_8_code_leaves_a_schema_9_database_alone(tmp_path, monkeypatch, schema):
    path = tmp_path / "pond.db"
    _old(path, schema, [("Leasekey", _at(9)), ("Fish Pond", _at(10))])
    store = _open(path)
    before = _dump(store.conn)
    store.close()
    conn = sqlite3.connect(str(path))
    try:
        with monkeypatch.context() as patch:
            patch.setattr(migrations, "SCHEMA_VERSION", 8)
            patch.setattr(migrations, "_STEPS", migrations._STEPS[:8])
            patch.setattr(projects, "backfill", lambda conn: 0)  # 1.18.0 had no projects backfill
            migrations.migrate(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 9
        assert _dump(conn) == before
        cursor = conn.execute("SELECT * FROM items")
        cols = [d[0] for d in cursor.description]
        items = [Item(**dict(zip(cols, row))) for row in cursor.fetchall()]
        assert sorted(item.project_id for item in items) == ["Fish Pond", "Leasekey"]
        cursor = conn.execute("SELECT * FROM events")
        cols = [d[0] for d in cursor.description]
        assert len([OldEvent(**dict(zip(cols, row))) for row in cursor.fetchall()]) == 2
        cursor = conn.execute("SELECT * FROM posts")
        assert [d[0] for d in cursor.description] == POSTS_1_18
    finally:
        conn.close()


@SCHEMAS
def test_a_failing_backfill_stops_the_start(tmp_path, monkeypatch, schema):
    path = tmp_path / "pond.db"
    _old(path, schema, [("Leasekey", _at(9))])

    def broken(conn):
        projects._insert(conn, "leasekey", "leasekey", "Leasekey", "Leasekey", _at(9))
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
        raise RuntimeError("backfill broke")

    monkeypatch.setattr(projects, "backfill", broken)
    store = Store(path)
    with pytest.raises(RuntimeError, match="backfill broke"):
        store.open()
    assert store.conn is None
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
    finally:
        conn.close()


def test_plan_is_pure_and_allocates_against_taken_and_itself():
    rows = [("Café", _at(11)), ("Cafe", _at(10)), ("Leasekey", _at(9)), ("CAFE", _at(12)), (None, _at(8)),
            ("   ", _at(8))]
    planned = projects.plan(rows, existing={"leasekey": "leasekey"}, taken={"leasekey", "cafe"})
    assert [(p.key, p.id, p.name, p.first_name) for p in planned] == [
        ("cafe", "cafe-2", "CAFE", "CAFE"),
        ("café", "cafe-3", "Café", "Café"),
    ]
    assert planned[0].spellings == [("CAFE", 1), ("Cafe", 1)]
    assert planned[1].spellings == [("Café", 1)]


def test_an_unreadable_time_is_logged_and_the_start_goes_on(tmp_path, caplog):
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=[("Leasekey", "not a time"), ("Acme", _at(9))])
    with caplog.at_level("WARNING", logger="mailbox"):
        store = _open(path)
    try:
        assert _projects(store.conn) == [("acme", "Acme", "Acme"), ("leasekey", "Leasekey", "Leasekey")]
        warnings = [r.getMessage() for r in caplog.records if "unreadable time" in r.getMessage()]
        assert warnings == ["[mailbox] projects: a posted name has an unreadable time"]
    finally:
        store.close()


def test_the_stored_name_is_the_planned_name(tmp_path):
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=[("One\nTwo", _at(9))])
    store = _open(path)
    try:
        planned = projects.plan([("One\nTwo", _at(9))], {}, set())
        assert _projects(store.conn) == [(planned[0].id, planned[0].name, planned[0].first_name)]
    finally:
        store.close()


@SCHEMAS
def test_a_long_name_also_answers_to_its_shown_name(tmp_path, schema):
    path = tmp_path / "pond.db"
    _old(path, schema, [("Acme\nsecond line", _at(9))])
    store = _open(path)
    try:
        assert _aliases(store.conn) == [("acme", "acme-second-line"), ("acme-second-line", "acme-second-line")]
    finally:
        store.close()


@SCHEMAS
def test_two_long_names_with_one_shown_name_both_start(tmp_path, schema):
    """Both are shown "Acme"; the older one gets the "acme" alias, the other none,
    and the start goes on (the pair is left to the suggestions)."""
    path = tmp_path / "pond.db"
    # Rows inserted newest first, so insertion order cannot be what decides.
    _old(path, schema, [("Acme\nthird line", _at(10)), ("Acme\nsecond line", _at(9))])
    store = _open(path)
    try:
        assert _projects(store.conn) == [("acme-second-line", "Acme", "Acme\nsecond line"),
                                         ("acme-third-line", "Acme", "Acme\nthird line")]
        assert _aliases(store.conn) == [("acme", "acme-second-line"), ("acme-second-line", "acme-second-line"),
                                        ("acme-third-line", "acme-third-line")]
    finally:
        store.close()


@SCHEMAS
def test_a_shown_name_another_planned_project_folds_to_is_left_to_it(tmp_path, schema):
    """"Acme\nsecond line" is older, but "acme" is the fold of the planned "Acme": that
    project keeps it."""
    path = tmp_path / "pond.db"
    _old(path, schema, [("Acme", _at(10)), ("Acme\nsecond line", _at(9))])
    store = _open(path)
    try:
        assert _aliases(store.conn) == [("acme", "acme"), ("acme-second-line", "acme-second-line")]
    finally:
        store.close()


def test_plan_gives_a_free_shown_fold_once():
    rows = [("Acme\nthird line", _at(10)), ("Acme\nsecond line", _at(9)), ("Leasekey\nx", _at(11))]
    planned = projects.plan(rows, existing={"leasekey": "leasekey"}, taken={"leasekey"})
    assert [(p.id, p.short_key) for p in planned] == [
        ("acme-second-line", "acme"), ("acme-third-line", None), ("leasekey-x", None)]
