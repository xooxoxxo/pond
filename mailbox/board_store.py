"""Transactional board operations on the same SQLite connection as admission and asks."""

from contextlib import contextmanager
import hashlib
import hmac
import json
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone

from mailbox import projects
from mailbox.admission import AdmissionError
from mailbox.board_rules import validate_message, validate_post, validate_reply

CAP = "Wait for an answer, or add to your open post."
PAGE = 100
OP_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")
HASH = re.compile(r"[0-9a-f]{64}")


def packed(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def bad(message, status=400):
    raise AdmissionError(status, message)


def check(errors):
    if errors:
        bad(errors[0])


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


class Board:
    def __init__(self, store, clock=time.time):
        self.store = store
        self.clock = clock

    @contextmanager
    def transaction(self):
        with self.store.event_transaction():
            db = self.store.conn.cursor()
            db.row_factory = sqlite3.Row
            try:
                yield db
            finally:
                db.close()

    def _post(self, db, post_id, principal, key=None):
        post = db.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if post is None:
            bad("post not found", 404)
        if principal["kind"] == "agent":
            if (
                principal["id"] != post["principal_id"]
                or not isinstance(key, str)
                or not hmac.compare_digest(post["key_hash"], digest(key))
            ):
                bad("post not found", 404)
        return post

    @staticmethod
    def _capacity(db, session):
        count = db.execute(
            "SELECT count(*) FROM posts WHERE session=? AND state='open'", (session,)
        ).fetchone()[0]
        if count >= 3:
            bad(CAP, 409)

    @staticmethod
    def _message(db, post_id, principal, kind, body, at, operation_id):
        author = "agent" if principal["kind"] == "agent" else "owner"
        db.execute(
            """INSERT INTO post_messages(post_id,author,auth,kind,body,at,operation_id)
                      VALUES (?,?,?,?,?,?,?)""",
            (post_id, author, principal["id"], kind, packed(body), at, operation_id),
        )
        return db.lastrowid

    @staticmethod
    def _notice(db, session, post_id, now):
        last = db.execute(
            "SELECT id,due_at FROM board_notices WHERE session=? ORDER BY due_at DESC LIMIT 1", (session,)
        ).fetchone()
        if last and last["due_at"] > now:
            notice = last["id"]
        else:
            due = max(now, last["due_at"] + 120) if last else now
            db.execute("INSERT INTO board_notices(session,due_at) VALUES (?,?)", (session, due))
            notice = db.lastrowid
        db.execute("INSERT OR IGNORE INTO board_notice_posts VALUES (?,?)", (notice, post_id))

    def mutate(self, db, principal, post_id, action, body):
        agent = principal["kind"] == "agent"
        if agent != (action in ("create", "messages")):
            bad("credential unavailable for this route", 403)
        allowed = {
            "create": {"project", "text", "from", "ask", "reply", "urgency", "editKeyHash"},
            "messages": {"text", "reply", "close", "editKey"},
            "reply": {"revision", "answer"},
            "archive": {"revision", "reason"},
        }
        if body.keys() - (allowed[action] | {"operationId"}):
            bad("unexpected fields")
        operation = body.get("operationId")
        if not isinstance(operation, str) or not OP_ID.fullmatch(operation):
            bad("invalid operationId")
        post = self._post(db, post_id, principal, body.get("editKey")) if post_id is not None else None
        target = post_id or "/posts"
        fingerprint = digest(packed([action, body]))
        saved = db.execute(
            """SELECT request_hash,result FROM board_operations
                              WHERE principal_id=? AND target=? AND operation_id=?""",
            (principal["id"], target, operation),
        ).fetchone()
        if saved:
            if saved["request_hash"] != fingerprint:
                bad("operationId has a different request", 409)
            return json.loads(saved["result"])
        now = self.clock()
        if action == "create":
            result = self._create(db, principal, body, now)
        elif agent:
            result = self._follow(db, post, principal, body, now)
        else:
            result = self._owner_act(db, post, principal, action, body, now)
        db.execute(
            "INSERT INTO board_operations VALUES (?,?,?,?,?,?)",
            (principal["id"], target, operation, fingerprint, packed(result), result["id"]),
        )
        return result

    def _create(self, db, principal, body, now):
        check(validate_post(body))
        keyhash = body.get("editKeyHash")
        if not isinstance(keyhash, str) or not HASH.fullmatch(keyhash):
            bad("invalid editKeyHash")
        if "ask" in body and not self.store.owns_ask(principal["id"], body["ask"]):
            bad("linked ask not found", 404)
        source = body["from"]
        session = source["session"]
        self._capacity(db, session)
        post_id = "p_" + str(uuid.uuid4())
        text = body["text"].replace("\r\n", "\n").replace("\r", "\n")
        db.execute("INSERT OR IGNORE INTO board_sessions VALUES (?,?,?)", (principal["id"], session, now))
        db.execute(
            """INSERT INTO posts(id,principal_id,session,project,source_json,first_text,reply_json,
                      ask_id,urgency,state,revision,created_at,updated_at,key_hash)
                      VALUES (?,?,?,?,?,?,?,?,?,'open',1,?,?,?)""",
            (
                post_id,
                principal["id"],
                session,
                body["project"],
                packed(source),
                text,
                packed(body.get("reply")),
                body.get("ask"),
                body.get("urgency", "normal"),
                now,
                now,
                keyhash,
            ),
        )
        turn = {"text": text}
        if "reply" in body:
            turn["reply"] = body["reply"]
        seq = self._message(db, post_id, principal, "post", turn, now, body["operationId"])
        db.execute("UPDATE posts SET turn_seq=? WHERE id=?", (seq, post_id))
        self._notice(db, session, post_id, now)
        projects.ensure(db, body["project"],
                        datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"))
        return {"id": post_id, "openUrl": "hook://p/" + post_id}

    def _follow(self, db, post, principal, body, now):
        check(validate_message(body))
        close = body.get("close", False)
        if type(close) is not bool or (close and "reply" in body):
            bad("invalid close")
        reopen = post["state"] == "archived" and not close
        if reopen:
            self._capacity(db, post["session"])
        if close and post["state"] != "open":
            bad("post is already archived", 409)
        new_turn = reopen or "reply" in body
        message = {"text": body["text"].replace("\r\n", "\n").replace("\r", "\n")}
        if "reply" in body:
            message["reply"] = body["reply"]
        seq = self._message(
            db, post["id"], principal, "close" if close else "message", message, now, body["operationId"]
        )
        state = "archived" if close else "open"
        rev = post["revision"] + 1
        db.execute(
            """UPDATE posts SET state=?,revision=?,updated_at=?,archived_at=?,archive_reason=?,
                      reply_json=?,turn_seq=? WHERE id=?""",
            (
                state,
                rev,
                now,
                now if close else None,
                "agent" if close else None,
                packed(body.get("reply")) if new_turn else post["reply_json"],
                seq if new_turn else post["turn_seq"],
                post["id"],
            ),
        )
        if close:
            self._clear_notices(db, post["id"])
        if new_turn:
            self._notice(db, post["session"], post["id"], now)
        return {"id": post["id"], "state": state, "revision": rev}

    @staticmethod
    def _clear_notices(db, post_id):
        # Keep the group timestamp for throttling but never wake a client for an older turn.
        db.execute("DELETE FROM board_notice_posts WHERE post_id=?", (post_id,))

    def _owner_act(self, db, post, principal, action, body, now):
        if not integer(body.get("revision"), 1):
            bad("invalid revision")
        if post["state"] != "open" or body["revision"] != post["revision"]:
            bad("stale turn", 409)
        control = json.loads(post["reply_json"])
        if action == "reply":
            check(validate_reply(control, body.get("answer")))
            kind, message = "answer", {"answer": body["answer"]}
        else:
            kind = body.get("reason")
            if kind not in ("seen", "manual") or (kind == "seen" and control):
                bad("invalid archive reason")
            message = {}
        self._message(db, post["id"], principal, kind, message, now, body["operationId"])
        rev = post["revision"] + 1
        db.execute(
            """UPDATE posts SET state='archived',revision=?,archived_at=?,updated_at=?,archive_reason=?
                      WHERE id=?""",
            (rev, now, now, kind, post["id"]),
        )
        self._clear_notices(db, post["id"])
        return {"id": post["id"], "state": "archived", "revision": rev}

    @staticmethod
    def _events(db, post_id, after):
        rows = db.execute(
            """SELECT seq,kind,author,body,at FROM post_messages
                             WHERE post_id=? AND seq>? ORDER BY seq LIMIT ?""",
            (post_id, after, PAGE + 1),
        ).fetchall()
        events = [
            {
                "seq": row["seq"],
                "kind": row["kind"],
                "author": row["author"],
                "at": row["at"],
                **json.loads(row["body"]),
            }
            for row in rows[:PAGE]
        ]
        return events, len(rows) > PAGE

    def info(self, db, post, idx=None):
        """A post's summary; `project` is the name its project shows now. Pass one
        projects.Index when summarising many posts."""
        idx = idx or projects.index(db)
        last = db.execute(
            "SELECT last_poll FROM board_sessions WHERE principal_id=? AND session=?",
            (post["principal_id"], post["session"]),
        ).fetchone()[0]
        return {
            "id": post["id"],
            "project": idx.shown(post["project"]),
            "from": json.loads(post["source_json"]),
            "text": post["first_text"],
            "reply": json.loads(post["reply_json"]),
            "ask": post["ask_id"],
            "urgency": post["urgency"],
            "state": post["state"],
            "revision": post["revision"],
            "turnSeq": post["turn_seq"],
            "updatedAt": post["updated_at"],
            "archiveReason": post["archive_reason"],
            "quiet": self.clock() - max(last, post["created_at"]) >= 7200,
        }

    def detail(self, db, principal, post_id, key, after):
        post = self._post(db, post_id, principal, key)
        events, more = self._events(db, post_id, after)
        return {**self.info(db, post), "events": events, "next": events[-1]["seq"] if more else None}

    def poll(self, db, principal, body):
        if principal["kind"] != "agent":
            bad("agent credential required", 403)
        items = body.get("posts")
        if set(body) != {"posts"} or not isinstance(items, list) or not 1 <= len(items) <= PAGE:
            bad("expected a bounded list of posts")
        result = []
        now = self.clock()
        idx = projects.index(db)
        for item in items:
            if (
                not isinstance(item, dict)
                or set(item) != {"id", "editKey", "after"}
                or not integer(item["after"])
            ):
                bad("invalid poll entry")
            if not isinstance(item["id"], str) or item["after"] > 2**63 - 1:
                bad("invalid post id")
            post = self._post(db, item["id"], principal, item["editKey"])
            db.execute(
                "UPDATE board_sessions SET last_poll=? WHERE principal_id=? AND session=?",
                (now, principal["id"], post["session"]),
            )
            events, more = self._events(db, post["id"], item["after"])
            result.append(
                {
                    "id": post["id"],
                    "project": idx.shown(post["project"]),
                    "text": post["first_text"],
                    "events": events,
                    "more": more,
                    "after": events[-1]["seq"] if events else item["after"],
                }
            )
        return {"posts": result}

    def sweep(self):
        with self.transaction() as db:
            expired = "SELECT id FROM posts WHERE archived_at IS NOT NULL AND archived_at<=?"
            before = (self.clock() - 180 * 86400,)
            # Historical Pond connections may have foreign_keys off. Delete children explicitly.
            for table in ("board_operations", "post_messages", "board_notice_posts"):
                db.execute(f"DELETE FROM {table} WHERE post_id IN ({expired})", before)
            db.execute(f"DELETE FROM posts WHERE id IN ({expired})", before)
            db.execute("""DELETE FROM board_sessions WHERE NOT EXISTS (SELECT 1 FROM posts
                          WHERE posts.principal_id=board_sessions.principal_id AND posts.session=board_sessions.session)""")
            db.execute(
                """DELETE FROM board_notices WHERE due_at < ? AND NOT EXISTS
                          (SELECT 1 FROM board_notice_posts WHERE notice_id=board_notices.id)""",
                (self.clock() - 120,),
            )

    def listing(self, db, query, cursor):
        where, params = [], []
        idx = projects.index(db)
        for field in ("state", "project", "session"):
            if field in query:
                value = query[field]
                if field == "state" and value not in ("open", "archived"):
                    bad("invalid state")
                root = idx.known(value) if field == "project" else None
                names = sorted(idx.names_of(root)) if root is not None else []
                if names:
                    # Every spelling posted under the project, so a rename or merge keeps it listed.
                    where.append("project IN (" + ",".join("?" * len(names)) + ")")
                    params.extend(names)
                else:
                    where.append(field + "=?")
                    params.append(value)
        if "q" in query:
            where.append("""EXISTS (SELECT 1 FROM post_messages m WHERE m.post_id=posts.id
                         AND instr(lower(m.body),lower(?))>0)""")
            params.append(query["q"])
        if cursor:
            where.append("((state='open' AND urgency='now'),updated_at,id)<(?,?,?)")
            params.extend(cursor)
        clause = " WHERE " + " AND ".join(where) if where else ""
        rows = db.execute(
            "SELECT posts.*, (state='open' AND urgency='now') AS urgent FROM posts"
            + clause
            + " ORDER BY urgent DESC,updated_at DESC,id DESC LIMIT ?",
            [*params, PAGE + 1],
        ).fetchall()
        shown = rows[:PAGE]
        return {
            "posts": [self.info(db, p, idx) for p in shown],
            "next": packed([shown[-1]["urgent"], shown[-1]["updated_at"], shown[-1]["id"]])
            if len(rows) > PAGE
            else None,
        }

    def notices(self, db, cursor):
        # A future group can have a smaller id than an already-due notice in another session.
        rows = db.execute(
            """SELECT n.id,n.due_at,n.session FROM board_notices n WHERE due_at<=?
                             AND (due_at,id)>(?,?) AND EXISTS (SELECT 1 FROM board_notice_posts e
                             JOIN posts p ON p.id=e.post_id WHERE e.notice_id=n.id AND p.state='open')
                             ORDER BY due_at,id LIMIT ?""",
            (self.clock(), *cursor, PAGE),
        ).fetchall()
        notices = []
        for row in rows:
            posts = db.execute(
                """SELECT p.id,p.urgency FROM posts p JOIN board_notice_posts e ON e.post_id=p.id
                                  WHERE e.notice_id=? AND p.state='open' ORDER BY p.id""",
                (row["id"],),
            ).fetchall()
            notices.append(
                {
                    "noticeId": row["id"],
                    "session": row["session"],
                    "posts": [p["id"] for p in posts],
                    "urgency": "now" if any(p["urgency"] == "now" for p in posts) else "normal",
                }
            )
        return {"notices": notices, "next": packed([rows[-1]["due_at"], rows[-1]["id"]]) if rows else None}
