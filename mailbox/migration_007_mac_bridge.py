"""Operator selection, client inventory and proof survive partial migration and restarts."""
DDL = (
    """CREATE TABLE IF NOT EXISTS mac_migration (
        singleton INTEGER PRIMARY KEY CHECK (singleton=1),
        owner_id TEXT NOT NULL REFERENCES owner_keys(id), owner_hash TEXT NOT NULL,
        did_read INTEGER NOT NULL DEFAULT 0, did_answer INTEGER NOT NULL DEFAULT 0,
        did_approve INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS migration_clients (
        name TEXT PRIMARY KEY NOT NULL, principal_id TEXT UNIQUE REFERENCES principals(id))""",
    """CREATE TABLE IF NOT EXISTS migration_use (
        principal_id TEXT PRIMARY KEY REFERENCES principals(id))""",
)
