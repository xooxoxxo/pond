"""`python3 -m mailbox.admin projects rehearse`: the backfill's plan, read-only, before the update."""
import hashlib
import sqlite3

import pytest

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


def _sidecars(path):
    return [path.with_name(path.name + suffix) for suffix in ("-wal", "-shm")]


def _assert_still_schema_8(path):
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'projects'").fetchone() is None
    finally:
        conn.close()


def test_rehearsal_writes_nothing(tmp_path, capsys):
    """With a live writer holding the -wal and -shm open (as the running Pond does)."""
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=LEASEKEY, posts=[("Acme", _epoch(9))])
    writer = sqlite3.connect(str(path))
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO settings (key, value) VALUES ('rehearsal-test', '1')")
        writer.commit()
        wal = _sidecars(path)[0]
        assert wal.exists() and wal.stat().st_size > 0
        before = (_digest(path), _digest(wal))
        code, out, _ = _rehearse(capsys, "--db", str(path))
        assert code == 0
        assert out.startswith("Names: 3. ")
        assert (_digest(path), _digest(wal)) == before
    finally:
        writer.close()
    _assert_still_schema_8(path)


def test_rehearsal_reads_a_bare_copy_of_a_wal_database(tmp_path, capsys):
    """`cp mailbox.db` alone: no -wal or -shm beside it, and none made."""
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=LEASEKEY)
    conn = sqlite3.connect(str(path))
    assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    conn.close()
    for sidecar in _sidecars(path):
        sidecar.unlink(missing_ok=True)
    before = _digest(path)
    files = sorted(tmp_path.iterdir())
    code, out, err = _rehearse(capsys, "--db", str(path))
    assert (code, err) == (0, "")
    assert '  leasekey: shown "Leasekey"; from "Leasekey" (5), "leasekey" (2)' in out.splitlines()
    assert sorted(tmp_path.iterdir()) == files
    assert _digest(path) == before


@pytest.mark.parametrize("folder", ["a#b", "50%", "why?"])
def test_a_path_with_uri_characters(tmp_path, capsys, folder):
    path = tmp_path / folder / "pond.db"
    path.parent.mkdir()
    _schema_8_db(path, items=LEASEKEY)
    code, out, err = _rehearse(capsys, "--db", str(path))
    assert (code, err) == (0, "")
    assert out.startswith("Names: 2. ")
    assert sorted(p.name for p in tmp_path.iterdir()) == [folder]


def test_names_print_escaped_on_one_line(tmp_path, capsys):
    path = tmp_path / "pond.db"
    _schema_8_db(path, items=[("Acme\x1b[31m", _at(9)), ("acme\x1b[31m", _at(10)), ("Fish\nPond", _at(11)),
                              ("Fish\nPond", _at(12)), ("fish pond", _at(13)), ("Café " + "y" * 200, _at(12))])
    code, out, _ = _rehearse(capsys, "--db", str(path))
    assert code == 0
    assert "\x1b" not in out and "Fish\nPond" not in out
    lines = out.splitlines()
    assert '  acme-31m: shown "acme\\x1b[31m"; from "acme\\x1b[31m" (1), "Acme\\x1b[31m" (1)' in lines
    assert '  fish-pond: shown "Fish"; from "Fish\\nPond" (2), "fish pond" (1)' in lines
    shortened = lines[lines.index("Shortened:") + 1]
    assert shortened.startswith('  cafe: shown "Café yyy') and shortened.endswith('…"')
    assert len(shortened) <= len('  cafe: shown ""') + 120


def test_printable_caps_at_120():
    from mailbox.projects import printable
    assert printable("a" * 120) == "a" * 120
    assert printable("a" * 121) == "a" * 119 + "…"
    assert printable("\x1b[0m\n") == "\\x1b[0m\\n"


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
