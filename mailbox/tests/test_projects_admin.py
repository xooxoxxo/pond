"""`python3 -m mailbox.admin projects rehearse`: the backfill's plan, read-only, before the update."""
import hashlib
import sqlite3

from mailbox import admin
from mailbox.project_keys import shorten
from mailbox.store import Store
from mailbox.tests.test_projects_migration import _at, _epoch, _schema_7_db, _schema_8_db

LEASEKEY = [("Leasekey", _at(h)) for h in range(8, 13)] + [("leasekey", _at(13)), ("leasekey", _at(14))]


def _rehearse(capsys, *args):
    code = admin.main(["projects", "rehearse", *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def test_rehearsal_lists_joins_and_the_shown_spelling(tmp_path, capsys):
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=LEASEKEY)
    code, out, _ = _rehearse(capsys, "--db", str(path))
    assert code == 0
    assert out.splitlines()[0] == "Names: 2. Projects after the update: 1."
    assert '  leasekey: shown "Leasekey"; from "Leasekey" (5), "leasekey" (2)' in out.splitlines()


def test_rehearsal_prints_every_section(tmp_path, capsys):
    long_name = "One " + "x" * 70
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=LEASEKEY + [("Acme", _at(9)), ("Acme — Site", _at(10)), (long_name, _at(11))],
                 posts=[("Café", _epoch(9))])
    code, out, _ = _rehearse(capsys, "--db", str(path))
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "Names: 6. Projects after the update: 5."
    assert lines[1] == "Joined:"
    assert lines[2] == '  leasekey: shown "Leasekey"; from "Leasekey" (5), "leasekey" (2)'
    assert lines[3] == "Shortened:"
    assert lines[4] == f'  one: shown "{shorten(long_name)}"'
    assert shorten(long_name) != long_name
    assert lines[5] == "Suggested, never automatic:"
    assert lines[6] == '  "Acme" and "Acme — Site" (prefix)'
    assert len(lines) == 7


def test_empty_sections_print_none(tmp_path, capsys):
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=[("Fish Pond", _at(9))])
    code, out, _ = _rehearse(capsys, "--db", str(path))
    assert code == 0
    assert out.splitlines() == ["Names: 1. Projects after the update: 1.",
                                "Joined:", "  none", "Shortened:", "  none", "Suggested, never automatic:", "  none"]


def test_rehearsal_writes_nothing(tmp_path, capsys):
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=LEASEKEY, posts=[("Acme", _epoch(9))])
    wal = path.with_name(path.name + "-wal")
    before = (_digest(path), _digest(wal))
    code, _, _ = _rehearse(capsys, "--db", str(path))
    assert code == 0
    assert (_digest(path), _digest(wal)) == before
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'projects'").fetchone() is None
    finally:
        conn.close()


def test_rehearsal_on_a_schema_7_database_has_no_posts(tmp_path, capsys):
    path = tmp_path / "pond.db"
    _schema_7_db(path, items=LEASEKEY)
    code, out, _ = _rehearse(capsys, "--db", str(path))
    assert code == 0
    assert '  leasekey: shown "Leasekey"; from "Leasekey" (5), "leasekey" (2)' in out.splitlines()


def test_rehearsal_on_a_schema_9_database(tmp_path, capsys):
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=LEASEKEY + [("Acme", _at(9))])
    store = Store(path)
    store.open()  # migrates to 9 and backfills
    store.close()
    conn = sqlite3.connect(str(path))
    conn.execute("""INSERT INTO items (id, source, title, status, project_id, lane, payload, links, created, updated)
                    VALUES ('new-1', 'xo-mailbox', 'An ask', 'open', 'Acme: Site', 'personal', '{}', '[]', ?, ?)""",
                 (_at(15), _at(15)))
    conn.commit()
    conn.close()
    code, out, _ = _rehearse(capsys, "--db", str(path))
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == "Names: 4. Projects after the update: 3."
    assert '  leasekey: shown "Leasekey"; from "Leasekey" (5), "leasekey" (2)' in lines
    assert '  "Acme" and "Acme: Site" (prefix)' in lines


def test_the_default_path_is_the_data_dir(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("MAILBOX_DATA_DIR", str(tmp_path))
    _schema_8_db(tmp_path / "mailbox.db", items=LEASEKEY)
    code, out, _ = _rehearse(capsys)
    assert code == 0
    assert out.startswith("Names: 2. ")


def test_a_missing_database_is_an_error_and_is_not_made(tmp_path, capsys):
    path = tmp_path / "none.db"
    code, out, err = _rehearse(capsys, "--db", str(path))
    assert code == 1
    assert out == ""
    assert err
    assert not path.exists()


def test_bad_arguments_print_the_usage(capsys):
    assert admin.main(["projects", "rehearse", "--db"]) == 2
    assert "projects rehearse" in capsys.readouterr().err
