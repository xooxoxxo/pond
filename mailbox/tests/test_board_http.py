from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from mailbox.board_store import digest
from mailbox.tests.test_admission_scope import pond
from mailbox.tests.test_server import call


def post(pond, text="Ready", **kwargs):
    body = dict(
        project="Demo",
        text=text,
        operationId=str(uuid4()),
        editKeyHash=digest("demo-post-key"),
        **{"from": {"agent": "codex", "session": "test-room", "machine": "workstation"}},
    )
    body.update(kwargs)
    return call(pond.base_url, "/posts", token="agent-a", body=body, method="POST")


def change(pond, path, token="desktop", **body):
    return call(pond.base_url, path, token=token, method="POST", body=body)


def test_answer_archive_followup_and_scoped_delivery(pond):
    op = str(uuid4())
    create = dict(reply={"kind": "yesno"}, operationId=op)
    code, result = post(pond, **create)
    assert code == 200, result
    assert post(pond, **create) == (200, result)
    assert post(pond, text="different", **create)[0] == 409
    pid = result["id"]
    path = "/posts/" + pid
    answer = dict(revision=1, operationId=str(uuid4()), answer={"picked": ["Yes"]})
    assert change(pond, path + "/reply", **answer)[0] == 200
    assert change(pond, path + "/reply", **answer)[0] == 200
    assert change(pond, path + "/reply", **{**answer, "operationId": str(uuid4())})[0] == 409
    poll = {"posts": [{"id": pid, "editKey": "demo-post-key", "after": 0}]}
    code, response = change(pond, "/posts/poll", "agent-a", **poll)
    assert code == 200, response
    event = response["posts"][0]["events"][-1]
    assert (event["author"], event["kind"], event["answer"]) == ("owner", "answer", {"picked": ["Yes"]})
    assert change(pond, "/posts/poll", "agent-b", **poll)[0] == 404
    assert call(pond.base_url, "/posts", token="agent-a")[0] == 403
    assert change(pond, path + "/reply", "agent-a", **answer)[0] == 403
    assert (
        change(
            pond,
            path + "/messages",
            "agent-a",
            editKey="demo-post-key",
            text="One more",
            reply={"kind": "text"},
            operationId=str(uuid4()),
        )[1]["state"]
        == "open"
    )
    detail = call(pond.base_url, path, token="desktop")[1]
    assert detail["turnSeq"] > event["seq"] and detail["reply"]["kind"] == "text"
    assert all(
        e.get("text") != "One more" for e in call(pond.base_url, "/events", token="agent-b")[1]["events"]
    )


def test_concurrent_cap_notifications_quiet_and_expiry(pond):
    board = pond.srv.service.board
    now = [10000]
    board.clock = lambda: now[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        result = list(pool.map(lambda i: post(pond, "Note " + str(i)), range(4)))
    assert sorted(code for code, _ in result) == [200, 200, 200, 409]
    ids = [res["id"] for code, res in result if code == 200]
    notices = lambda: call(pond.base_url, "/posts/notices", token="desktop")[1]["notices"]
    assert len(notices()) == 1
    now[0] += 120
    assert sorted(len(n["posts"]) for n in notices()) == [1, 2]
    now[0] += 7200
    path = "/posts/" + ids[0]
    assert call(pond.base_url, path, token="desktop")[1]["quiet"]
    change(pond, "/posts/poll", "agent-a", posts=[{"id": ids[0], "editKey": "demo-post-key", "after": 0}])
    assert not call(pond.base_url, path, token="desktop")[1]["quiet"]
    assert change(pond, path + "/archive", revision=1, reason="seen", operationId=str(uuid4()))[0] == 200
    now[0] += 180 * 86400
    board.sweep()
    assert call(pond.base_url, path, token="desktop")[0] == 404
    assert call(pond.base_url, "/posts/" + ids[1], token="desktop")[0] == 200


def test_board_wire_vectors(pond):
    import json
    from pathlib import Path
    from mailbox.tests.gen_board_vectors import wire_cases

    fixture = json.loads(Path(__file__).with_name("board-wire-vectors.json").read_text())
    assert fixture == wire_cases()
    post_id = ""
    for case in fixture["cases"]:
        path = case["path"].replace("{post}", post_id)
        raw = json.dumps(case.get("body")).replace("{post}", post_id)
        code, response = call(
            pond.base_url, path, token=case["credential"], method=case["method"], body=json.loads(raw)
        )
        assert code == case["status"], (case["name"], response)
        for k, v in case.get("required", {}).items():
            assert response[k] == v
        if case["name"] == "create":
            post_id = response["id"]
        if case["name"] == "lost create response":
            assert response["id"] == post_id
        if case["name"] == "poster polls":
            assert response["posts"][0]["events"][-1]["answer"] == {"picked": ["Yes"]}


def test_owner_pages_urgency_and_archive_search(pond, monkeypatch):
    from mailbox import board_store

    monkeypatch.setattr(board_store, "PAGE", 1)
    first = post(pond, "quiet by the brook")[1]["id"]
    urgent = post(pond, "Please check", urgency="now")[1]["id"]
    from urllib.parse import quote

    page = call(pond.base_url, "/posts?state=open", token="desktop")[1]
    assert [p["id"] for p in page["posts"]] == [urgent]
    more = call(pond.base_url, "/posts?state=open&after=" + quote(page["next"]), token="desktop")[1]
    assert [p["id"] for p in more["posts"]] == [first]
    assert more["next"] is None
    assert (
        change(
            pond, "/posts/" + first + "/archive", reason="manual", revision=1, operationId="archive-first"
        )[0]
        == 200
    )
    search = call(pond.base_url, "/posts?state=archived&q=BROOK", token="desktop")[1]
    assert [p["id"] for p in search["posts"]] == [first]


def test_reopen_cancels_expiry_and_notices_use_independent_sessions(pond):
    board = pond.srv.service.board
    now = [9000]
    board.clock = lambda: now[0]
    post_id = post(pond)[1]["id"]
    other = {"agent": "codex", "machine": "workstation", "session": "second-session"}
    assert post(pond, **{"from": other})[0] == 200
    groups = call(pond.base_url, "/posts/notices", token="desktop")[1]["notices"]
    assert {g["session"] for g in groups} == {"test-room", "second-session"}
    path = "/posts/" + post_id
    assert change(pond, path + "/archive", reason="manual", revision=1, operationId="archive")[0] == 200
    now[0] += 179 * 86400
    assert (
        change(
            pond, path + "/messages", "agent-a", editKey="demo-post-key", text="Resumed", operationId="reopen"
        )[0]
        == 200
    )
    now[0] += 2 * 86400
    board.sweep()
    assert call(pond.base_url, path, token="desktop")[1]["state"] == "open"
    assert call(pond.base_url, path, token="pending")[0] == 403
    adm = pond.srv.service.admission
    agent_id = adm.me("agent-a")["id"]
    adm.revoke("desktop", agent_id)
    assert (
        change(
            pond, "/posts/poll", "agent-a", posts=[{"id": post_id, "editKey": "demo-post-key", "after": 0}]
        )[0]
        == 401
    )
