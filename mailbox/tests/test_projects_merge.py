"""Owner routes on projects: POST /projects/{id}/merge folds one project into
another, POST /projects/{id}/unmerge undoes it at any time."""
import time

from mailbox.tests.test_admission import member
from mailbox.tests.test_admission_scope import pond  # noqa: F401 — the fixture
from mailbox.tests.test_projects_routes import _ask, _listing, _logs, _patch, _project, _rows, _sql
from mailbox.tests.test_server import call


def _merge(pond, project_id, body, token="desktop"):
    return call(pond.base_url, f"/projects/{project_id}/merge", token=token, method="POST", body=body)


def _unmerge(pond, project_id, body, token="desktop"):
    return call(pond.base_url, f"/projects/{project_id}/unmerge", token=token, method="POST", body=body)


def _home(pond, item_id):
    code, body = call(pond.base_url, f"/asks/{item_id}", token="desktop")
    assert code == 200, body
    return body["item"]["projectRef"]["id"]


def test_merge(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    before = _listing(pond)
    code, body = _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})
    assert code == 200, body
    assert body == _listing(pond)
    assert body["revision"] == before["revision"] + 1
    fish, acme = _project(body, "fish-pond"), _project(body, "acme")
    assert fish["mergedInto"] == "acme" and fish["revision"] == 2 and fish["open"] == 0
    assert acme["mergedInto"] is None and acme["revision"] == 2 and acme["open"] == 2
    principal = _rows(pond, "SELECT id FROM principals WHERE kind = 'device'")[0][0]
    assert _logs(pond, "merge") == [("fish-pond", "acme", "Acme", None, principal)]


def test_post_under_each_old_name(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Acme — Site, Shop")
    assert _merge(pond, "acme-site-shop", {"revision": 1, "into": "acme"})[0] == 200
    for name in ("acme", "Acme — Site, Shop", "ACME — site, shop"):
        assert _home(pond, _ask(pond, name, "a new one for " + name)) == "acme", name


def test_merge_post_under_both_undo(pond):  # noqa: F811
    by_acme = _ask(pond, "Acme")
    by_fish = _ask(pond, "Fish Pond")
    moved = _ask(pond, "Acme", "moved by hand")
    _sql(pond, "INSERT INTO ask_project (item_id, project_id) VALUES (?, 'fish-pond')", (moved,))
    assert _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})[0] == 200
    between_acme = _ask(pond, "Acme", "posted while merged")
    between_fish = _ask(pond, "fish pond", "posted while merged too")
    assert {_home(pond, i) for i in (by_acme, by_fish, moved, between_acme, between_fish)} == {"acme"}
    code, body = _unmerge(pond, "fish-pond", {"revision": 2})
    assert code == 200, body
    assert body == _listing(pond)
    fish, acme = _project(body, "fish-pond"), _project(body, "acme")
    assert fish["mergedInto"] is None and fish["revision"] == 3 and acme["revision"] == 3
    assert (fish["open"], acme["open"]) == (3, 2)
    assert [_home(pond, i) for i in (by_acme, between_acme)] == ["acme", "acme"]
    assert [_home(pond, i) for i in (by_fish, between_fish, moved)] == ["fish-pond"] * 3
    assert [row[:2] for row in _logs(pond, "unmerge")] == [("fish-pond", "acme")]


def test_rename_to_the_merged_name_then_undo(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    assert _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})[0] == 200
    code, body = _patch(pond, "acme", {"revision": 2, "name": "Fish Pond"})
    assert code == 200, body
    assert _project(body, "acme")["name"] == "Fish Pond"
    code, body = _unmerge(pond, "fish-pond", {"revision": 2})
    assert code == 200, body
    assert _project(body, "fish-pond")["name"] == "Fish Pond"
    assert _project(body, "acme")["name"] == "Acme"
    assert _project(body, "acme")["aliases"] == ["acme"]


def test_a_new_name_given_to_the_kept_project_stays(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    assert _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})[0] == 200
    assert _patch(pond, "acme", {"revision": 2, "name": "Acme Works"})[0] == 200
    code, body = _unmerge(pond, "fish-pond", {"revision": 2})
    assert code == 200, body
    assert _project(body, "acme")["name"] == "Acme Works"
    assert _project(body, "fish-pond")["name"] == "Fish Pond"


def test_a_name_gone_to_another_project_is_not_restored(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    _ask(pond, "Leasekey")
    assert _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})[0] == 200
    assert _patch(pond, "acme", {"revision": 2, "name": "Fish Pond"})[0] == 200
    assert _merge(pond, "leasekey", {"revision": 1, "into": "acme"})[0] == 200
    assert _patch(pond, "acme", {"revision": 4, "name": "Leasekey"})[0] == 200
    code, body = _unmerge(pond, "fish-pond", {"revision": 2})
    assert code == 200 and _project(body, "acme")["name"] == "Leasekey", body
    # Its name at the second merge, "Fish Pond", is Fish Pond's own again.
    code, body = _unmerge(pond, "leasekey", {"revision": 2})
    assert code == 200, body
    assert [_project(body, p)["name"] for p in ("acme", "fish-pond", "leasekey")] == ["Acme", "Fish Pond", "Leasekey"]


def test_merge_twice_is_safe(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    first = _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})
    second = _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})
    assert first[0] == second[0] == 200
    assert first[1] == second[1]
    assert len(_logs(pond, "merge")) == 1


def test_undo_twice_is_safe(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    assert _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})[0] == 200
    first = _unmerge(pond, "fish-pond", {"revision": 2})
    second = _unmerge(pond, "fish-pond", {"revision": 2})
    assert first[0] == second[0] == 200
    assert first[1] == second[1]
    assert len(_logs(pond, "unmerge")) == 1


def test_undo_of_a_project_never_merged_writes_nothing(pond):  # noqa: F811
    _ask(pond, "Acme")
    before = _listing(pond)
    assert _unmerge(pond, "acme", {"revision": 7}) == (200, before)
    assert _logs(pond, "unmerge") == []


def test_two_devices_at_once(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    now = int(time.time())
    admission = pond.srv.service.admission
    candidate = member(admission, "device", "laptop", now)
    admission.decide("desktop", candidate["id"], "approve", candidate["code"], now)
    assert _patch(pond, "fish-pond", {"revision": 1, "name": "Fish Pond Two"})[0] == 200
    code, body = _merge(pond, "fish-pond", {"revision": 1, "into": "acme"}, token="laptop")
    assert code == 409
    assert body == {"error": "project changed", "projects": _listing(pond)}
    assert _project(body["projects"], "fish-pond")["mergedInto"] is None
    assert _logs(pond, "merge") == []


def test_a_stale_revision_on_undo(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    assert _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})[0] == 200
    code, body = _unmerge(pond, "fish-pond", {"revision": 1})
    assert code == 409 and body == {"error": "project changed", "projects": _listing(pond)}
    assert _project(body["projects"], "fish-pond")["mergedInto"] == "acme"


def test_merge_into_a_merged_project_is_refused(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    _ask(pond, "Leasekey")
    assert _merge(pond, "fish-pond", {"revision": 1, "into": "acme"})[0] == 200
    before = _listing(pond)
    for project_id, into in (("leasekey", "fish-pond"), ("fish-pond", "leasekey")):
        code, body = _merge(pond, project_id, {"revision": 1 if project_id == "leasekey" else 2, "into": into})
        assert code == 409 and body == {"error": "project changed", "projects": before}, (project_id, body)
    assert _listing(pond) == before
    assert len(_logs(pond, "merge")) == 1


def test_merge_into_itself(pond):  # noqa: F811
    _ask(pond, "Acme")
    code, body = _merge(pond, "acme", {"revision": 1, "into": "acme"})
    assert code == 400 and body["error"] == "invalid request" and body["details"], body
    assert _logs(pond, "merge") == []


def test_unknown_projects(pond):  # noqa: F811
    _ask(pond, "Acme")
    assert _merge(pond, "nope", {"revision": 1, "into": "acme"}) == (404, {"error": "not found"})
    assert _merge(pond, "acme", {"revision": 1, "into": "nope"}) == (404, {"error": "not found"})
    assert _unmerge(pond, "nope", {"revision": 1}) == (404, {"error": "not found"})


def test_bad_bodies(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    for body in ({}, {"revision": 1}, {"into": "acme"}, {"revision": "1", "into": "acme"},
                 {"revision": True, "into": "acme"}, {"revision": 1, "into": 7}, {"revision": 1, "into": ""},
                 {"revision": 1, "into": "acme", "extra": 1}):
        code, answer = _merge(pond, "fish-pond", body)
        assert code == 400 and answer["error"] == "invalid request" and answer["details"], (body, answer)
    for body in ({}, {"revision": "2"}, {"revision": 2, "into": "acme"}):
        code, answer = _unmerge(pond, "fish-pond", body)
        assert code == 400 and answer["error"] == "invalid request" and answer["details"], (body, answer)
    assert call(pond.base_url, "/projects/fish-pond/merge", token="desktop", method="POST", raw=b"[1]")[0] == 400
    assert _logs(pond, "merge") == []


def test_agents_cannot_merge_or_undo(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    assert _merge(pond, "fish-pond", {"revision": 1, "into": "acme"}, token="agent-a")[0] == 403
    assert _unmerge(pond, "fish-pond", {"revision": 1}, token="agent-a")[0] == 403
    assert call(pond.base_url, "/projects/fish-pond/merge", method="POST", body={"revision": 1, "into": "acme"})[0] == 401
    assert _logs(pond, "merge") == []


def test_other_post_routes_under_projects_are_not_found(pond):  # noqa: F811
    _ask(pond, "Acme")
    for path in ("/projects", "/projects/acme", "/projects/acme/x", "/projects//merge", "/projects/acme/merge/x"):
        assert call(pond.base_url, path, token="desktop", method="POST", body={})[0] == 404, path
