"""Schema 9: the projects tables, and a project made at post time (an ask, a bug
or a board post)."""
import threading

import pytest

from mailbox import migrations, projects
from mailbox.service import Service
from mailbox.store import Store
from mailbox.telegram import DisabledTelegram
from mailbox.tests.test_admission_scope import pond  # noqa: F401 — the fixture
from mailbox.tests.test_board_http import post as board_post

NOW = "2026-12-23T09:00:00+00:00"

# The column lists of Pond 1.18.0: schema 9 adds none.
ITEMS_1_18 = ["id", "source", "title", "anchor_date", "anchor_time", "anchor_end", "all_day", "recurrence",
              "status", "snooze_until", "pinned", "rolling", "priority", "project_id", "lane", "payload_type",
              "payload", "links", "created", "updated", "completed_at"]
EVENTS_1_18 = ["seq", "item_id", "kind", "actor", "text", "at"]
POSTS_1_18 = ["id", "principal_id", "session", "project", "source_json", "first_text", "reply_json", "ask_id",
              "urgency", "state", "revision", "turn_seq", "created_at", "updated_at", "archived_at",
              "archive_reason", "key_hash"]


@pytest.fixture
def service(tmp_path):
    store = Store(tmp_path / "mailbox.db")
    store.open()
    yield Service(store, DisabledTelegram(), "personal")
    store.close()


def _projects(conn):
    return conn.execute("SELECT id, name, first_name, merged_into, revision FROM projects ORDER BY id").fetchall()


def _aliases(conn):
    return conn.execute("SELECT alias_key, project_id FROM project_aliases ORDER BY alias_key").fetchall()


def test_a_post_makes_a_project_and_an_alias(service):
    service.post("Leasekey", "Rotate the key")
    conn = service.store.conn
    assert _projects(conn) == [("leasekey", "Leasekey", "Leasekey", None, 1)]
    assert _aliases(conn) == [("leasekey", "leasekey")]
    assert projects.revision(conn) == 1


def test_another_spelling_joins_and_changes_nothing(service):
    service.post("Leasekey", "Rotate the key")
    service.post("leasekey", "Check the lease")
    conn = service.store.conn
    assert _projects(conn) == [("leasekey", "Leasekey", "Leasekey", None, 1)]
    assert _aliases(conn) == [("leasekey", "leasekey")]
    assert projects.revision(conn) == 1


def test_a_taken_key_gets_a_suffix(service):
    service.post("Cafe", "Order beans")
    service.post("Café", "Order cups")
    conn = service.store.conn
    assert [row[:3] for row in _projects(conn)] == [("cafe", "Cafe", "Cafe"), ("cafe-2", "Café", "Café")]
    assert _aliases(conn) == [("cafe", "cafe"), ("café", "cafe-2")]
    assert projects.revision(conn) == 2


def test_no_project_for_null_or_empty(service):
    conn = service.store.conn
    assert projects.ensure(conn, None, NOW) is None
    assert projects.ensure(conn, "", NOW) is None
    assert projects.ensure(conn, "   ", NOW) is None
    assert _projects(conn) == [] and _aliases(conn) == []
    assert projects.revision(conn) == 0


def test_a_bug_makes_a_project(service):
    from mailbox.store import Item
    item = Item(id="bug-1", source="xo-mailbox", title="Crash", project_id="Acme", lane="personal",
                payload="{}", created=NOW, updated=NOW)
    service.store.insert_bug(item, "sig", "trace")
    assert [row[0] for row in _projects(service.store.conn)] == ["acme"]


def test_a_board_post_makes_a_project(pond):  # noqa: F811
    code, result = board_post(pond, project="Fish Pond")
    assert code == 200, result
    conn = pond.srv.service.store.conn
    assert ("fish-pond", "Fish Pond") in [row[:2] for row in _projects(conn)]
    assert ("fish-pond", "fish-pond") in _aliases(conn)


def test_concurrent_posts_make_one_project(service):
    barrier = threading.Barrier(2)
    errors = []

    def go(name, ask):
        try:
            barrier.wait()
            service.post(name, ask)
        except Exception as exc:  # noqa: BLE001 — reported below
            errors.append(exc)

    threads = [threading.Thread(target=go, args=("Acme", "First ask")),
               threading.Thread(target=go, args=("acme", "Second ask"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    conn = service.store.conn
    assert len(_projects(conn)) == 1 and _projects(conn)[0][0] == "acme"
    assert _aliases(conn) == [("acme", "acme")]
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 2


def test_ensure_reuses_an_alias_after_a_lost_race(service, monkeypatch):
    """The alias primary key is the second guard: when another writer made the alias
    between the lookup and the insert, the insert fails, its project row goes, and the
    alias is read again."""
    conn = service.store.conn
    assert projects.ensure(conn, "Acme", NOW) == "acme"
    conn.commit()
    real, calls = projects._alias, []

    def stale_then_real(c, key):
        calls.append(key)
        return None if len(calls) == 1 else real(c, key)

    monkeypatch.setattr(projects, "_alias", stale_then_real)
    assert projects.ensure(conn, "ACME", NOW) == "acme"
    conn.commit()
    assert _projects(conn) == [("acme", "Acme", "Acme", None, 1)]
    assert projects.revision(conn) == 1
    assert projects.allocate_id(conn, "acme") == "acme-2"


def test_a_long_name_also_answers_to_its_shown_name(service):
    """An old ask's name "Acme\nsecond line" is shown "Acme": "acme" becomes its alias
    too, so a later "Acme" joins it rather than making a second project shown "Acme"."""
    conn = service.store.conn
    assert projects.ensure(conn, "Acme\nsecond line", NOW) == "acme-second-line"
    conn.commit()
    assert _aliases(conn) == [("acme", "acme-second-line"), ("acme-second-line", "acme-second-line")]
    service.post("Acme", "Order beans")
    assert [row[:3] for row in _projects(conn)] == [("acme-second-line", "Acme", "Acme\nsecond line")]
    assert projects.revision(conn) == 1


def test_a_taken_shown_name_is_left_to_its_project(service):
    service.post("Acme", "Order beans")
    conn = service.store.conn
    assert projects.ensure(conn, "Acme\nsecond line", NOW) == "acme-second-line"
    conn.commit()
    assert _aliases(conn) == [("acme", "acme"), ("acme-second-line", "acme-second-line")]


def test_schema_9_tables_exist_and_items_columns_are_unchanged(service):
    conn = service.store.conn
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"projects", "project_aliases", "ask_project", "project_log", "project_not_same"} <= names
    assert conn.execute("PRAGMA user_version").fetchone()[0] == migrations.SCHEMA_VERSION == 9

    def columns(table):
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]

    assert columns("items") == ITEMS_1_18
    assert columns("events") == EVENTS_1_18
    assert columns("posts") == POSTS_1_18
