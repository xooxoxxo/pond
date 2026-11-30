"""Admitted board endpoints. Every request checks the credential in the data transaction."""

import json
import math
import time

from mailbox.board_store import bad


def _cursor(value, *, notices):
    try:
        parts = json.loads(value)
        if not isinstance(parts, list):
            raise ValueError()
        if notices:
            stamp, key = parts
            if type(key) is not int or not 0 <= key < 2**63:
                raise ValueError()
        else:
            urgent, stamp, key = parts
            if type(urgent) is not int or urgent not in (0, 1) or not isinstance(key, str):
                raise ValueError()
        if type(stamp) not in (int, float) or not math.isfinite(stamp):
            raise ValueError()
        return parts
    except (TypeError, ValueError, OverflowError):
        bad("invalid cursor")


def dispatch(handler, route):
    board = handler.server.service.board
    admission = handler.server.service.admission
    body = handler._json_body() if handler.command == "POST" else {}
    if body is None:
        return
    query = {k: v[-1] for k, v in handler._query().items()}
    with board.transaction() as db:
        if admission.mode == "legacy":
            bad("board requires native admission", 403)
        principal = admission._authenticate(handler._bearer(), int(time.time()))
        if handler.command == "POST":
            if not route:
                result = board.mutate(db, principal, None, "create", body)
            elif route == ["poll"]:
                result = board.poll(db, principal, body)
            elif len(route) == 2 and route[1] in ("messages", "reply", "archive"):
                result = board.mutate(db, principal, route[0], route[1], body)
            else:
                bad("not found", 404)
        elif not route or route == ["notices"]:
            if principal["kind"] != "device":
                bad("approved device required", 403)
            if route:
                cursor = _cursor(query["after"], notices=True) if "after" in query else (0, 0)
                result = board.notices(db, cursor)
            else:
                cursor = _cursor(query["after"], notices=False) if "after" in query else None
                result = board.listing(db, query, cursor)
        elif len(route) == 1:
            after = query.get("after", "0")
            if not after.isascii() or not after.isdecimal() or len(after) > 18:
                bad("invalid event cursor")
            result = board.detail(db, principal, route[0], handler.headers.get("X-Hook-Edit-Key"), int(after))
        else:
            bad("not found", 404)
    handler.send_json(result, 200)
