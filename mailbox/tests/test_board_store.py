from mailbox import migrations
from mailbox.store import Store


def test_board_migration_keeps_legacy_rows_and_can_run_twice(tmp_path, monkeypatch):
    path = tmp_path / "pond.db"
    store = Store(path)
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "_STEPS", tuple(step for step in migrations._STEPS if step[0] <= 7))
        patch.setattr(migrations, "SCHEMA_VERSION", 7)
        patch.setattr(migrations.projects, "backfill", lambda conn: 0)  # schema 7 code had none
        store.open()
        store.conn.execute("INSERT INTO settings(key, value) VALUES (?, ?)", ("before-board", "true"))
        store.conn.commit()
        store.close()
    store.open()
    migrations.migrate(store.conn)
    names = {r[0] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"posts", "post_messages", "board_sessions", "board_operations", "board_notices"} <= names
    assert store.conn.execute("PRAGMA user_version").fetchone() == (migrations.SCHEMA_VERSION,)
    assert store.conn.execute("SELECT value FROM settings WHERE key='before-board'").fetchone() == ("true",)
    assert store.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    store.close()
