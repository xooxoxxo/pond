"""Owner route on asks: POST /asks/{id}/move {"from", "to"} moves an open ask to
another project. It is never an answer: it wakes no one and clears no wait."""
from mailbox.tests.test_admission_scope import pond  # noqa: F401 — the fixture
from mailbox.tests.test_projects_merge import _merge, _unmerge
from mailbox.tests.test_projects_routes import _ask, _listing, _project, _rows, _sql
from mailbox.tests.test_server import call, hcall, post_ask
from mailbox.tests.test_step_wait import WAIT_DOC

ANSWER_KINDS = {"reply", "resolved", "declined", "reopened", "answer", "problem", "message"}


def _move(pond, item_id, body, token="desktop"):
    return call(pond.base_url, f"/asks/{item_id}/move", token=token, method="POST", body=body)


def _ref(pond, item_id, token="desktop"):
    code, body = call(pond.base_url, f"/asks/{item_id}", token=token)
    assert code == 200, body
    return body["item"]["projectRef"]


def _events(pond, item_id, token="desktop"):
    code, body = call(pond.base_url, "/events?limit=500", token=token)
    assert code == 200, body
    return [e for e in body["events"] if e["itemId"] == item_id]


def _moved_rows(pond):
    return _rows(pond, "SELECT item_id, project_id FROM ask_project")


def _move_logs(pond):
    return _rows(pond, "SELECT project_id, item_id, old, new, device FROM project_log WHERE kind = 'move'")


def test_move(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    before = _listing(pond)
    _sql(pond, "UPDATE items SET updated = '2000-01-01T00:00:00+00:00' WHERE id = ?", (item_id,))
    code, body = _move(pond, item_id, {"from": "acme", "to": "fish-pond"})
    assert code == 200, body
    assert set(body) == {"item"}
    ref = body["item"]["projectRef"]
    assert ref == {"id": "fish-pond", "name": "Fish Pond", "firstName": "Fish Pond", "home": "Fish Pond"}
    assert body["item"]["projectId"] == "Fish Pond"
    assert _ref(pond, item_id) == ref
    assert _moved_rows(pond) == [(item_id, "fish-pond")]
    after = _listing(pond)
    assert after["revision"] == before["revision"] + 1
    assert (_project(after, "acme")["open"], _project(after, "fish-pond")["open"]) == (0, 2)
    moved = [e for e in _events(pond, item_id) if e["kind"] == "moved"]
    assert len(moved) == 1
    assert moved[0]["actor"] == "owner" and moved[0]["text"] == "Fish Pond"
    assert moved[0]["auth"] == "owner-key"
    assert _rows(pond, "SELECT updated FROM items WHERE id = ?", (item_id,))[0][0] > "2000"
    principal = _rows(pond, "SELECT id FROM principals WHERE kind = 'device'")[0][0]
    assert _move_logs(pond) == [("fish-pond", item_id, "acme", "fish-pond", principal)]


def test_move_twice_is_safe(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    first = _move(pond, item_id, {"from": "acme", "to": "fish-pond"})
    revision = _listing(pond)["revision"]
    second = _move(pond, item_id, {"from": "acme", "to": "fish-pond"})
    assert first[0] == second[0] == 200
    assert first[1]["item"]["projectRef"] == second[1]["item"]["projectRef"]
    assert _listing(pond)["revision"] == revision
    assert len([e for e in _events(pond, item_id) if e["kind"] == "moved"]) == 1
    assert len(_move_logs(pond)) == 1


def test_moving_back_deletes_the_row(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    assert _move(pond, item_id, {"from": "acme", "to": "fish-pond"})[0] == 200
    code, body = _move(pond, item_id, {"from": "fish-pond", "to": "acme"})
    assert code == 200, body
    assert body["item"]["projectRef"]["id"] == "acme"
    assert _moved_rows(pond) == []
    assert [e["text"] for e in _events(pond, item_id) if e["kind"] == "moved"] == ["Fish Pond", "Acme"]


def test_a_move_back_to_the_merged_root_keeps_the_row(pond):  # noqa: F811
    # Posted under Acme, Acme merged into Leasekey; moved away and back to Leasekey.
    item_id = _ask(pond, "Acme")
    _ask(pond, "Leasekey")
    _ask(pond, "Fish Pond")
    assert _merge(pond, "acme", {"revision": 1, "into": "leasekey"})[0] == 200
    assert _move(pond, item_id, {"from": "leasekey", "to": "fish-pond"})[0] == 200
    assert _move(pond, item_id, {"from": "fish-pond", "to": "leasekey"})[0] == 200
    assert _moved_rows(pond) == [(item_id, "leasekey")]
    # Undoing the merge leaves it where the owner put it.
    assert _unmerge(pond, "acme", {"revision": 2})[0] == 200
    assert _ref(pond, item_id)["id"] == "leasekey"


def test_a_moved_event_carries_the_service_clock(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    stamp = "2031-05-06T07:08:09+00:00"
    pond.srv.service._stamp = lambda dt=None: stamp
    assert _move(pond, item_id, {"from": "acme", "to": "fish-pond"})[0] == 200
    assert [e["at"] for e in _events(pond, item_id) if e["kind"] == "moved"] == [stamp]
    assert _rows(pond, "SELECT updated FROM items WHERE id = ?", (item_id,))[0][0] == stamp
    assert _rows(pond, "SELECT at FROM project_log WHERE kind = 'move'")[0][0] == stamp


def test_a_closed_ask_stays(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    _sql(pond, "UPDATE items SET status = 'done' WHERE id = ?", (item_id,))
    assert _move(pond, item_id, {"from": "acme", "to": "fish-pond"}) == (409, {"error": "ask is closed"})
    assert _moved_rows(pond) == [] and _move_logs(pond) == []


def test_a_stale_from_answers_the_latest(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    _ask(pond, "Leasekey")
    assert _move(pond, item_id, {"from": "acme", "to": "fish-pond"})[0] == 200
    code, body = _move(pond, item_id, {"from": "acme", "to": "leasekey"})
    assert code == 409
    assert set(body) == {"error", "projects", "item"}
    assert body["error"] == "project changed"
    assert body["projects"] == _listing(pond)
    assert body["item"]["projectRef"]["id"] == "fish-pond"
    assert _moved_rows(pond) == [(item_id, "fish-pond")]


def test_a_merged_target_answers_the_latest(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    _ask(pond, "Leasekey")
    _sql(pond, "UPDATE projects SET merged_into = 'leasekey' WHERE id = 'fish-pond'")
    code, body = _move(pond, item_id, {"from": "acme", "to": "fish-pond"})
    assert code == 409 and body["error"] == "project changed"
    assert body["projects"] == _listing(pond)
    assert _moved_rows(pond) == []


def test_unknown_ask_or_project(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    assert _move(pond, "nope", {"from": "acme", "to": "acme"}) == (404, {"error": "not found"})
    assert _move(pond, item_id, {"from": "acme", "to": "nope"}) == (404, {"error": "not found"})


def test_bad_bodies(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    for body in ({}, {"to": "fish-pond"}, {"from": "acme"}, {"from": "acme", "to": 7},
                 {"from": "", "to": "fish-pond"}, {"from": "acme", "to": "fish-pond", "extra": 1}):
        code, answer = _move(pond, item_id, body)
        assert code == 400 and answer["error"] == "invalid request" and answer["details"], (body, answer)
    assert call(pond.base_url, f"/asks/{item_id}/move", token="desktop", method="POST", raw=b"[1]")[0] == 400


def test_agents_cannot_move(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    assert _move(pond, item_id, {"from": "acme", "to": "fish-pond"}, token="agent-a") == (
        403, {"error": "approved device required"})
    assert _move(pond, item_id, {"from": "acme", "to": "fish-pond"}, token="agent-b")[0] == 404
    assert _moved_rows(pond) == []


def test_a_move_is_not_an_answer(pond):  # noqa: F811
    pond.srv.service.store.set_setting("corrections_enabled", "1")
    code, posted = post_ask(pond.base_url, "agent-a", project="Acme", ask=None, instructable=WAIT_DOC)
    assert code == 201, posted
    item_id = posted["item"]["id"]
    _ask(pond, "Fish Pond")
    revision = posted.get("revision") or {}
    answer = {"answers": [{"step": "2", "picked": ["Logs"]}], **{k: revision[k] for k in ("rev", "hash") if k in revision}}
    code, body = hcall(pond.base_url, f"/asks/{item_id}/answers", "desktop", method="POST", body=answer)
    assert code == 200, body
    wait = hcall(pond.base_url, f"/asks/{item_id}", "desktop", protocol=5)[1]["item"]["stepWait"]
    seen = {e["seq"] for e in _events(pond, item_id, token="agent-a")}
    assert _move(pond, item_id, {"from": "acme", "to": "fish-pond"})[0] == 200
    item = hcall(pond.base_url, f"/asks/{item_id}", "desktop", protocol=5)[1]["item"]
    assert item["stepWait"] == wait and item["status"] == "open"
    new = [e for e in _events(pond, item_id, token="agent-a") if e["seq"] not in seen]
    assert [e["kind"] for e in new] == ["moved"]
    assert not [e for e in new if e["actor"] == "owner" and e["kind"] in ANSWER_KINDS]
    # The owner's attention signal (an append's quiet window) never counts a move.
    from mailbox.service import OWNER_ATTENTION_KINDS
    assert "moved" not in OWNER_ATTENTION_KINDS


def test_an_answer_still_reaches_the_asking_agent(pond):  # noqa: F811
    item_id = _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    assert _move(pond, item_id, {"from": "acme", "to": "fish-pond"})[0] == 200
    code, body = call(pond.base_url, f"/asks/{item_id}/reply", token="desktop", method="POST",
                      body={"text": "Use the blue one"})
    assert code == 200, body
    code, seen = call(pond.base_url, f"/asks/{item_id}", token="agent-a")
    assert code == 200
    assert seen["item"]["projectRef"]["id"] == "fish-pond"
    replies = [e for e in _events(pond, item_id, token="agent-a") if e["kind"] == "reply"]
    assert [e["text"] for e in replies] == ["Use the blue one"]
    assert call(pond.base_url, f"/asks/{item_id}", token="agent-b")[0] == 404
    assert _events(pond, item_id, token="agent-b") == []


def test_board_posts_cannot_be_moved(pond):  # noqa: F811
    from mailbox.tests.test_board_http import post as board_post
    code, made = board_post(pond, project="Acme")
    assert code in (200, 201), made
    _ask(pond, "Fish Pond")
    post_id = made["post"]["id"] if "post" in made else made["id"]
    code, _ = call(pond.base_url, f"/posts/{post_id}/move", token="desktop", method="POST",
                   body={"from": "acme", "to": "fish-pond"})
    assert code == 404
