"""Message board data is kept in side tables so previous binaries can still serve asks."""

DDL = (
    """CREATE TABLE IF NOT EXISTS board_sessions (
        principal_id TEXT NOT NULL REFERENCES principals(id), session TEXT NOT NULL,
        last_poll REAL NOT NULL, PRIMARY KEY(principal_id, session))""",
    """CREATE TABLE IF NOT EXISTS posts (
        id TEXT PRIMARY KEY, principal_id TEXT NOT NULL, session TEXT NOT NULL, project TEXT NOT NULL,
        source_json TEXT NOT NULL, first_text TEXT NOT NULL, reply_json TEXT, ask_id TEXT,
        urgency TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('open','archived')),
        revision INTEGER NOT NULL, turn_seq INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL, updated_at REAL NOT NULL, archived_at REAL, archive_reason TEXT,
        key_hash TEXT NOT NULL,
        FOREIGN KEY(principal_id,session) REFERENCES board_sessions(principal_id,session))""",
    "CREATE INDEX IF NOT EXISTS posts_session_state ON posts(session,state)",
    "CREATE INDEX IF NOT EXISTS posts_state_activity ON posts(state,updated_at DESC,id)",
    "CREATE INDEX IF NOT EXISTS posts_project_activity ON posts(project,updated_at DESC,id)",
    """CREATE TABLE IF NOT EXISTS post_messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
        author TEXT NOT NULL, auth TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
        at REAL NOT NULL, operation_id TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS post_messages_history ON post_messages(post_id,seq)",
    """CREATE TABLE IF NOT EXISTS board_operations (
        principal_id TEXT NOT NULL REFERENCES principals(id), target TEXT NOT NULL, operation_id TEXT NOT NULL,
        request_hash TEXT NOT NULL, result TEXT NOT NULL, post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
        PRIMARY KEY(principal_id,target,operation_id))""",
    """CREATE TABLE IF NOT EXISTS board_notices (
        id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, due_at REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS board_notices_session_due ON board_notices(session,due_at DESC)",
    """CREATE TABLE IF NOT EXISTS board_notice_posts (
        notice_id INTEGER NOT NULL REFERENCES board_notices(id) ON DELETE CASCADE,
        post_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
        PRIMARY KEY(notice_id,post_id))""",
)
