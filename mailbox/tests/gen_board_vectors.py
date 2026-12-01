"""Build the synthetic cross-client cases for board message text and typed replies."""

import json
from pathlib import Path


def cases():
    result = []

    def message(name, text, valid=True):
        result.append({"name": name, "kind": "message", "input": {"text": text}, "valid": valid})

    def control(name, reply, valid=True):
        result.append({"name": name, "kind": "control", "input": reply, "valid": valid})

    def answer(name, reply, value, valid=True):
        result.append({"name": name, "kind": "answer", "control": reply, "input": value, "valid": valid})

    message("1000 code points", "é" * 1000)
    message("1001 code points", "é" * 1001, False)
    message("12 CRLF lines", "\r\n".join(["Hi"] * 12))
    message("13 lines", "\n".join(["Hi"] * 13), False)
    message("fenced command", "```sh\necho ok\n```", False)
    message("command in prose", "Could you check the deployment?")
    message("shell line", "$ echo example", False)
    message("prompt pointer", "Approve in Telegram.", False)
    message("hidden character", "Hello\u200bworld", False)
    control("six choices", {"kind": "choice", "choices": list("ABCDEF")})
    control("seven choices", {"kind": "choice", "choices": list("ABCDEFG")}, False)
    for count in (60, 61):
        control(f"label of {count}", {"kind": "choice", "choices": ["a" * count]}, count == 60)
    control("duplicate label", {"kind": "choice", "choices": ["A", {"label": "A", "text": "Explain"}]}, False)
    control("backwards dates", {"kind": "date", "min": "2028-03-01", "max": "2028-02-29"}, False)
    dates = {"kind": "date", "min": "2028-02-28", "max": "2028-02-29"}
    answer("leap day", dates, {"date": "2028-02-29"})
    answer("invalid leap day", {"kind": "date"}, {"date": "2027-02-29"}, False)
    answer("outside bounds", dates, {"date": "2028-03-01"}, False)
    answer("Yes", {"kind": "yesno"}, {"picked": ["Yes"]})
    answer("invalid yesno", {"kind": "yesno"}, {"picked": ["Maybe"]}, False)
    answer(
        "words on a choice",
        {"kind": "choice", "choices": [{"label": "Other", "text": "Which?"}, "Default"]},
        {"picked": ["Other"], "text": "Tomorrow"},
    )
    for count in (8000, 8001):
        answer(
            f"{count} multiline code points",
            {"kind": "text"},
            {"text": "X\n" + "a" * (count - 2)},
            count == 8000,
        )
    return {"pond": "1.18.0", "cases": result}


def wire_cases():
    from hashlib import sha256

    create = {
        "project": "Demo",
        "text": "Ready?",
        "reply": {"kind": "yesno"},
        "from": {"agent": "codex", "machine": "example", "session": "fixture"},
        "editKeyHash": sha256(b"fixture-edit-key").hexdigest(),
        "operationId": "create-1",
    }
    answer = {"revision": 1, "operationId": "answer-1", "answer": {"picked": ["Yes"]}}
    poll = {"posts": [{"id": "{post}", "editKey": "fixture-edit-key", "after": 0}]}
    cases = []

    def add(name, token, method, path, status, body=None, required=None):
        case = {"name": name, "method": method, "path": path, "credential": token, "status": status}
        if body is not None:
            case["body"] = body
        if required is not None:
            case["required"] = required
        cases.append(case)

    add("create", "agent-a", "POST", "/posts", 200, create)
    add("lost create response", "agent-a", "POST", "/posts", 200, create)
    add(
        "linked ask unavailable",
        "agent-a",
        "POST",
        "/posts",
        404,
        {**create, "ask": "fixture-missing", "operationId": "linked"},
    )
    add(
        "owner answers",
        "desktop",
        "POST",
        "/posts/{post}/reply",
        200,
        answer,
        {"state": "archived", "revision": 2},
    )
    add(
        "owner retries",
        "desktop",
        "POST",
        "/posts/{post}/reply",
        200,
        answer,
        {"state": "archived", "revision": 2},
    )
    add("stale answer", "desktop", "POST", "/posts/{post}/reply", 409, {**answer, "operationId": "answer-2"})
    add("poster polls", "agent-a", "POST", "/posts/poll", 200, poll)
    add("other poster", "agent-b", "POST", "/posts/poll", 404, poll)
    add("owner role required", "agent-a", "POST", "/posts/{post}/reply", 403, answer)
    add(
        "agent follows up",
        "agent-a",
        "POST",
        "/posts/{post}/messages",
        200,
        {"editKey": "fixture-edit-key", "operationId": "follow", "text": "One more"},
        {"state": "open", "revision": 3},
    )
    add(
        "agent closes",
        "agent-a",
        "POST",
        "/posts/{post}/messages",
        200,
        {"editKey": "fixture-edit-key", "operationId": "close", "text": "All set", "close": True},
        {"state": "archived", "revision": 4},
    )
    return {"pond": "1.18.0", "cases": cases}


if __name__ == "__main__":
    for name, suite in (("board-vectors.json", cases()), ("board-wire-vectors.json", wire_cases())):
        Path(__file__).with_name(name).write_text(
            json.dumps(suite, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
