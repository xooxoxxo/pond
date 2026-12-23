"""Schema 9 (project names): projects, their aliases, moved asks, a log and the
pairs the owner said are not the same. Side tables only: `items`, `events` and
`posts` keep their columns, so older code still reads the database.

`project_not_same` stores each pair with `a < b`. `project_log` meanings: rename
(`old`, `new` names); merge (`project_id` absorbed, `other_id` kept, `old` = the
kept project's name at that moment); unmerge (`project_id`, `other_id` the former
kept); move (`item_id`, `old` = from id, `new` = to id); not-same (`project_id`,
`other_id`).
"""

DDL = (
    """CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, first_name TEXT NOT NULL,
  merged_into TEXT REFERENCES projects(id), revision INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL, updated TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS project_aliases (alias_key TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id))""",
    "CREATE INDEX IF NOT EXISTS project_aliases_project ON project_aliases(project_id)",
    """CREATE TABLE IF NOT EXISTS ask_project (item_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id))""",
    """CREATE TABLE IF NOT EXISTS project_log (seq INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK (kind IN ('rename','merge','unmerge','move','not-same')), project_id TEXT NOT NULL,
  other_id TEXT, item_id TEXT, old TEXT, new TEXT, at TEXT NOT NULL, device TEXT)""",
    """CREATE TABLE IF NOT EXISTS project_not_same (a TEXT NOT NULL, b TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (a, b))""",
)
