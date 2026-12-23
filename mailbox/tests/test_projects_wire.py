"""Schema 9 on the wire: every ask answers with the project's name shown now
(`projectId`) and its `projectRef`; GET /asks carries `projectsRevision`; board
posts show and filter by the project."""
import logging

from mailbox import projects
from mailbox.tests.test_admission_scope import pond  # noqa: F401 — the fixture
from mailbox.tests.test_board_http import post as board_post
from mailbox.tests.test_server import call, post_ask

LEASEKEY = {"id": "leasekey", "name": "Leasekey", "firstName": "Leasekey", "home": "Leasekey"}


def _conn(pond):
    return pond.srv.service.store.conn


def _sql(pond, statement, params=()):
    store = pond.srv.service.store
    with store._lock:
        store.conn.execute(statement, params)
        store.conn.commit()


def _ask(pond, project):
    # A distinct ask text per project: the same text again is the same ask (deduped).
    code, body = post_ask(pond.base_url, "agent-a", project=project, ask="rotate the key for " + project)
    assert code in (200, 201), body
    return body


def _listed(pond, item_id, token="desktop"):
    code, body = call(pond.base_url, "/asks", token=token)
    assert code == 200, body
    return next(i for i in body["items"] if i["id"] == item_id)


def _detail(pond, item_id, token="desktop"):
    code, body = call(pond.base_url, f"/asks/{item_id}", token=token)
    assert code == 200, body
    return body["item"]


def test_each_ask_carries_its_project(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    posted = _ask(pond, "leasekey")
    item_id = posted["item"]["id"]
    for wire in (posted["item"], _listed(pond, item_id), _detail(pond, item_id),
                 _listed(pond, item_id, "agent-a"), _detail(pond, item_id, "agent-a")):
        assert wire["projectId"] == "Leasekey"
        assert wire["projectRef"] == LEASEKEY


def test_a_renamed_project_shows_its_new_name(pond):  # noqa: F811
    item_id = _ask(pond, "Leasekey")["item"]["id"]
    _sql(pond, "UPDATE projects SET name = 'Lease Key' WHERE id = 'leasekey'")
    renamed = {"id": "leasekey", "name": "Lease Key", "firstName": "Leasekey", "home": "Leasekey"}
    code, acked = call(pond.base_url, f"/asks/{item_id}/ack", token="agent-a", method="POST", body={})
    assert code == 200, acked
    code, replied = call(pond.base_url, f"/asks/{item_id}/reply", token="desktop", method="POST",
                         body={"text": "Use the blue one"})
    assert code == 200, replied
    for wire in (_listed(pond, item_id), _detail(pond, item_id), acked["item"], replied["item"]):
        assert wire["projectId"] == "Lease Key"
        assert wire["projectRef"] == renamed


def test_a_merged_project_shows_the_kept_one(pond):  # noqa: F811
    _ask(pond, "Acme")
    item_id = _ask(pond, "Fish Pond")["item"]["id"]
    _sql(pond, "UPDATE projects SET merged_into = 'acme' WHERE id = 'fish-pond'")
    _sql(pond, "UPDATE projects SET name = 'Acme Co' WHERE id = 'acme'")
    for wire in (_listed(pond, item_id), _detail(pond, item_id)):
        assert wire["projectId"] == "Acme Co"
        assert wire["projectRef"] == {"id": "acme", "name": "Acme Co", "firstName": "Acme", "home": "Fish Pond"}


def test_a_merge_chain_reaches_the_root(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Leasekey")
    item_id = _ask(pond, "Fish Pond")["item"]["id"]
    _sql(pond, "UPDATE projects SET merged_into = 'leasekey' WHERE id = 'fish-pond'")
    _sql(pond, "UPDATE projects SET merged_into = 'acme' WHERE id = 'leasekey'")
    assert _listed(pond, item_id)["projectRef"] == {"id": "acme", "name": "Acme", "firstName": "Acme",
                                                   "home": "Fish Pond"}


def test_a_moved_ask_follows_its_row(pond):  # noqa: F811
    _ask(pond, "Acme")
    item_id = _ask(pond, "Leasekey")["item"]["id"]
    _sql(pond, "INSERT INTO ask_project (item_id, project_id) VALUES (?, 'acme')", (item_id,))
    for wire in (_listed(pond, item_id), _detail(pond, item_id)):
        assert wire["projectId"] == "Acme"
        assert wire["projectRef"] == {"id": "acme", "name": "Acme", "firstName": "Acme", "home": "Acme"}


def test_asks_list_has_projects_revision(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    _ask(pond, "Acme")
    code, body = call(pond.base_url, "/asks", token="desktop")
    assert code == 200
    store = pond.srv.service.store
    with store._lock:
        assert body["projectsRevision"] == projects.revision(store.conn) == 2


def test_no_project_gives_no_ref(pond):  # noqa: F811
    item_id = _ask(pond, "Leasekey")["item"]["id"]
    _sql(pond, "UPDATE items SET project_id = NULL WHERE id = ?", (item_id,))
    for wire in (_listed(pond, item_id), _detail(pond, item_id)):
        assert wire["projectId"] is None
        assert wire["projectRef"] is None


def test_an_unknown_fold_falls_back_to_the_posted_name(pond, caplog):  # noqa: F811
    item_id = _ask(pond, "Café")["item"]["id"]
    _sql(pond, "DELETE FROM project_aliases")
    with caplog.at_level(logging.WARNING, logger="mailbox"):
        wire = _listed(pond, item_id)
    assert wire["projectId"] == "Café"
    assert wire["projectRef"] == {"id": "cafe", "name": "Café", "firstName": "Café", "home": "Café"}
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "Café" not in warnings[0]


def test_board_posts_follow_rename_and_merge(pond):  # noqa: F811
    code, made = board_post(pond, project="acme")
    assert code == 200, made
    _sql(pond, "UPDATE projects SET name = 'Acme Works' WHERE id = 'acme'")
    poll = {"posts": [{"id": made["id"], "editKey": "demo-post-key", "after": 0}]}
    code, polled = call(pond.base_url, "/posts/poll", token="agent-a", method="POST", body=poll)
    assert code == 200, polled
    assert polled["posts"][0]["project"] == "Acme Works"
    assert call(pond.base_url, "/posts/" + made["id"], token="desktop")[1]["project"] == "Acme Works"
    for spelling in ("acme", "Acme", "Acme%20Works"):
        code, listed = call(pond.base_url, "/posts?project=" + spelling, token="desktop")
        assert code == 200, listed
        assert [(p["id"], p["project"]) for p in listed["posts"]] == [(made["id"], "Acme Works")]
    # A merge: posts under the merged project show and list under the kept one.
    code, other = board_post(pond, project="Fish Pond", text="Another")
    assert code == 200, other
    _sql(pond, "UPDATE projects SET merged_into = 'acme' WHERE id = 'fish-pond'")
    code, listed = call(pond.base_url, "/posts?project=acme", token="desktop")
    assert sorted(p["id"] for p in listed["posts"]) == sorted([made["id"], other["id"]])
    assert {p["project"] for p in listed["posts"]} == {"Acme Works"}
    code, listed = call(pond.base_url, "/posts?project=Nobody", token="desktop")
    assert code == 200 and listed["posts"] == []
