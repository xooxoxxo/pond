"""Owner routes on projects: GET /projects lists them, PATCH /projects/{id}
renames one or marks two as not the same."""
import time

from mailbox import projects
from mailbox.project_keys import similar, skeleton
from mailbox.tests.test_admission_scope import pond  # noqa: F401 — the fixture
from mailbox.tests.test_owner import http_approved, req
from mailbox.tests.test_server import _running, call, post_ask


def _sql(pond, statement, params=()):
    store = pond.srv.service.store
    with store._lock:
        store.conn.execute(statement, params)
        store.conn.commit()


def _rows(pond, statement, params=()):
    store = pond.srv.service.store
    with store._lock:
        return store.conn.execute(statement, params).fetchall()


def _ask(pond, project, text=None):
    code, body = post_ask(pond.base_url, "agent-a", project=project, ask=text or "rotate the key for " + project)
    assert code in (200, 201), body
    return body["item"]["id"]


def _listing(pond, token="desktop"):
    code, body = call(pond.base_url, "/projects", token=token)
    assert code == 200, body
    return body


def _project(listing, project_id):
    return next(p for p in listing["projects"] if p["id"] == project_id)


def _patch(pond, project_id, body, token="desktop"):
    return call(pond.base_url, f"/projects/{project_id}", token=token, method="PATCH", body=body)


def _revision_of(pond, project_id):
    return _project(_listing(pond), project_id)["revision"]


def _logs(pond, kind):
    return _rows(pond, "SELECT project_id, other_id, old, new, device FROM project_log WHERE kind = ?", (kind,))


def test_listing_shows_every_project_with_its_aliases_and_open_asks(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    _ask(pond, "leasekey", "another one")
    _ask(pond, "Acme")
    moved = _ask(pond, "Fish Pond")
    _ask(pond, "Fish Pond", "the second fish")
    # Fish Pond merged into Acme, and one of its asks moved to Leasekey by hand.
    _sql(pond, "UPDATE projects SET merged_into = 'acme' WHERE id = 'fish-pond'")
    _sql(pond, "INSERT INTO ask_project (item_id, project_id) VALUES (?, 'leasekey')", (moved,))
    closed = _ask(pond, "Acme", "a closed one")
    _sql(pond, "UPDATE items SET status = 'done' WHERE id = ?", (closed,))
    listing = _listing(pond)
    assert listing["revision"] == projects.revision(pond.srv.service.store.conn)
    assert listing["suggestions"] == []
    assert [p["id"] for p in listing["projects"]] == ["acme", "fish-pond", "leasekey"]
    assert _project(listing, "leasekey") == {
        "id": "leasekey", "name": "Leasekey", "firstName": "Leasekey", "mergedInto": None,
        "revision": 1, "aliases": ["leasekey"], "open": 3}
    assert _project(listing, "acme")["open"] == 2
    fish = _project(listing, "fish-pond")
    assert fish["mergedInto"] == "acme" and fish["open"] == 0 and fish["aliases"] == ["fish-pond"]


def test_rename(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    before = _listing(pond)
    code, body = _patch(pond, "leasekey", {"revision": 1, "name": "Lease Key Pro"})
    assert code == 200, body
    leasekey = _project(body, "leasekey")
    assert leasekey["name"] == "Lease Key Pro" and leasekey["firstName"] == "Leasekey"
    assert leasekey["aliases"] == ["lease-key-pro", "leasekey"]
    assert leasekey["revision"] == 2
    assert body["revision"] == before["revision"] + 1
    assert body == _listing(pond)
    principal = _rows(pond, "SELECT id FROM principals WHERE kind = 'device'")[0][0]
    assert _logs(pond, "rename") == [("leasekey", None, "Leasekey", "Lease Key Pro", principal)]
    # The new name and the old one both reach it.
    item_id = _ask(pond, "lease key pro")
    assert call(pond.base_url, f"/asks/{item_id}", token="desktop")[1]["item"]["projectRef"]["id"] == "leasekey"


def test_rename_twice_is_safe(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    first = _patch(pond, "leasekey", {"revision": 1, "name": "Lease Key"})
    second = _patch(pond, "leasekey", {"revision": 1, "name": "Lease Key"})
    assert first[0] == second[0] == 200
    assert first[1] == second[1]
    assert len(_logs(pond, "rename")) == 1


def test_a_renamed_name_is_trimmed(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    # The current name with spaces around it is the same name: nothing changes.
    code, body = _patch(pond, "leasekey", {"revision": 1, "name": " Leasekey "})
    assert code == 200, body
    assert _project(body, "leasekey")["name"] == "Leasekey" and _project(body, "leasekey")["revision"] == 1
    assert _logs(pond, "rename") == []
    code, body = _patch(pond, "leasekey", {"revision": 1, "name": "\t Lease Key  "})
    assert code == 200, body
    assert _project(body, "leasekey")["name"] == "Lease Key"
    assert _logs(pond, "rename")[0][3] == "Lease Key"


def test_a_case_change_is_a_rename_without_a_new_alias(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    code, body = _patch(pond, "leasekey", {"revision": 1, "name": "LeaseKey"})
    assert code == 200, body
    assert _project(body, "leasekey")["name"] == "LeaseKey"
    assert _project(body, "leasekey")["aliases"] == ["leasekey"]
    assert len(_logs(pond, "rename")) == 1


def test_a_stale_revision_answers_the_latest(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    assert _patch(pond, "leasekey", {"revision": 1, "name": "Lease Key"})[0] == 200
    code, body = _patch(pond, "leasekey", {"revision": 1, "name": "Lease Key Two"})
    assert code == 409
    assert body == {"error": "project changed", "projects": _listing(pond)}
    assert _project(body["projects"], "leasekey")["name"] == "Lease Key"


def test_another_projects_name_is_in_use(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    _ask(pond, "Fish Pond")
    for name in ("Fish Pond", "fish pond", "FISH_POND"):
        code, body = _patch(pond, "leasekey", {"revision": 1, "name": name})
        assert (code, body) == (409, {"error": "name in use", "project": "fish-pond"})
    assert _logs(pond, "rename") == []


def test_a_name_kept_by_a_renamed_project_is_still_in_use(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    _ask(pond, "Fish Pond")
    assert _patch(pond, "fish-pond", {"revision": 1, "name": "Pond"})[0] == 200
    code, body = _patch(pond, "leasekey", {"revision": 1, "name": "Fish Pond"})
    assert (code, body) == (409, {"error": "name in use", "project": "fish-pond"})


def test_the_name_of_a_project_merged_into_it_is_free(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    _sql(pond, "UPDATE projects SET merged_into = 'acme' WHERE id = 'fish-pond'")
    code, body = _patch(pond, "acme", {"revision": 1, "name": "Fish Pond"})
    assert code == 200, body
    acme = _project(body, "acme")
    assert acme["name"] == "Fish Pond" and acme["aliases"] == ["acme"]


def test_a_merged_project_cannot_be_renamed(pond):  # noqa: F811
    _ask(pond, "Acme")
    _ask(pond, "Fish Pond")
    _sql(pond, "UPDATE projects SET merged_into = 'acme' WHERE id = 'fish-pond'")
    code, body = _patch(pond, "fish-pond", {"revision": 1, "name": "Pond"})
    assert code == 409
    assert body == {"error": "project changed", "projects": _listing(pond)}


def test_bad_names(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    for name, detail in (("", "name: missing"), ("  ", "name: missing"), ("a" * 61, "name: too long"),
                         ("Lease\nKey", None), (7, "name: must be a string"),
                         ("ghp_" + "a" * 36, "name: secret-like value")):
        code, body = _patch(pond, "leasekey", {"revision": 1, "name": name})
        assert code == 400 and body["error"] == "invalid name", (name, body)
        assert body["details"] and (detail is None or body["details"] == [detail]), (name, body)
    assert _patch(pond, "leasekey", {"revision": 1, "name": "a" * 60})[0] == 200
    assert _logs(pond, "rename")[0][3] == "a" * 60


def test_unknown_project(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    assert _patch(pond, "nope", {"revision": 1, "name": "Acme"}) == (404, {"error": "not found"})
    assert _patch(pond, "nope", {"revision": 1, "notSame": "leasekey"}) == (404, {"error": "not found"})
    assert _patch(pond, "leasekey", {"revision": 1, "notSame": "nope"}) == (404, {"error": "not found"})


def test_bad_bodies(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    _ask(pond, "Acme")
    for body in ({}, {"revision": 1}, {"name": "Acme Co"}, {"revision": "1", "name": "Acme Co"},
                 {"revision": True, "name": "Acme Co"}, {"revision": 1, "name": "Acme Co", "extra": 1},
                 {"revision": 1, "name": "Acme Co", "notSame": "acme"}, {"revision": 1, "notSame": 7},
                 {"revision": 1, "notSame": "leasekey"}):
        code, answer = _patch(pond, "leasekey", body)
        assert code == 400 and answer["error"] == "invalid request" and answer["details"], (body, answer)
    assert call(pond.base_url, "/projects/leasekey", token="desktop", method="PATCH", raw=b"[1]")[0] == 400


def test_not_the_same(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    _ask(pond, "Acme")
    before = _listing(pond)
    code, body = _patch(pond, "leasekey", {"revision": 1, "notSame": "acme"})
    assert code == 200, body
    assert _project(body, "leasekey")["revision"] == 2 and _project(body, "acme")["revision"] == 2
    assert body["revision"] == before["revision"] + 1
    again = _patch(pond, "leasekey", {"revision": 1, "notSame": "acme"})
    reverse = _patch(pond, "acme", {"revision": 1, "notSame": "leasekey"})
    assert again == reverse == (200, body)
    assert [row[:2] for row in _rows(pond, "SELECT a, b FROM project_not_same")] == [("acme", "leasekey")]
    assert [row[:2] for row in _logs(pond, "not-same")] == [("leasekey", "acme")]


def test_not_the_same_with_a_stale_revision(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    _ask(pond, "Acme")
    assert _patch(pond, "leasekey", {"revision": 1, "name": "Lease Key"})[0] == 200
    code, body = _patch(pond, "leasekey", {"revision": 1, "notSame": "acme"})
    assert code == 409 and body == {"error": "project changed", "projects": _listing(pond)}


def test_agents_cannot_read_or_change_projects(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    assert call(pond.base_url, "/projects", token="agent-a")[0] == 403
    assert _patch(pond, "leasekey", {"revision": 1, "name": "Acme"}, token="agent-a")[0] == 403
    assert call(pond.base_url, "/projects")[0] == 401
    assert _revision_of(pond, "leasekey") == 1


def test_other_patch_routes_are_not_found(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    for path in ("/projects", "/projects/leasekey/x", "/asks"):
        assert call(pond.base_url, path, token="desktop", method="PATCH", body={})[0] == 404, path


def test_legacy_needs_the_owner_key_and_logs_it(tmp_path):
    for running in _running(tmp_path):
        srv, base_url, token = running
        assert post_ask(base_url, token, project="Leasekey")[0] == 201
        assert req(base_url, "/projects", token)[0] == 200
        assert req(base_url, "/projects", None)[0] == 401
        body = {"revision": 1, "name": "Lease Key"}
        assert req(base_url, "/projects/leasekey", token, method="PATCH", body=body)[0] == 403
        assert req(base_url, "/projects/leasekey", None, method="PATCH", body=body)[0] == 401
        secret, key_id = http_approved(srv, base_url, token)
        assert req(base_url, "/projects/leasekey", token, method="PATCH", body=body, key="wrong")[0] == 403
        code, answer = req(base_url, "/projects/leasekey", token, method="PATCH", body=body, key=secret)
        assert code == 200, answer
        with srv.service.store._lock:
            logged = srv.service.store.conn.execute("SELECT device FROM project_log").fetchall()
        assert logged == [(key_id,)]


def test_suggestions(pond):  # noqa: F811
    for name in ("Café", "Cafe", "Acme", "Acme — Site, Shop", "C", "C++"):
        _ask(pond, name)
    assert [p["id"] for p in _listing(pond)["projects"]] == ["acme", "acme-site-shop", "c", "c-2", "cafe", "cafe-2"]
    assert _listing(pond)["suggestions"] == [
        {"projects": ["acme", "acme-site-shop"], "reason": "prefix"},
        {"projects": ["cafe", "cafe-2"], "reason": "alike"},
    ]
    # Marked as not the same: never suggested again, from either side.
    assert _patch(pond, "acme-site-shop", {"revision": 1, "notSame": "acme"})[0] == 200
    assert _listing(pond)["suggestions"] == [{"projects": ["cafe", "cafe-2"], "reason": "alike"}]
    # Merged: a merged project is never suggested.
    code, body = call(pond.base_url, "/projects/cafe-2/merge", token="desktop", method="POST",
                      body={"revision": 1, "into": "cafe"})
    assert code == 200 and body["suggestions"] == [], body
    assert _listing(pond)["suggestions"] == []


def _brute_suggestions(active, not_same=()):
    """The reference: `similar` on every pair (test only)."""
    found = []
    for i, (a_id, a) in enumerate(active):
        for b_id, b in active[i + 1:]:
            pair = tuple(sorted((a_id, b_id)))
            if pair in not_same:
                continue
            reason = similar(a, b)
            if reason is not None:
                found.append({"projects": list(pair), "reason": reason})
    return sorted(found, key=lambda s: s["projects"])[:projects.SUGGESTIONS_MAX]


def _generated(count):
    """(id, name) of `count` generated projects: look-alikes, prefixes and plain names."""
    shapes = ("Acme {n}", "Acme {n} — Site, Shop", "Café {n}", "Cafe {n}", "C{n}", "C{n}++",
              "Leasekey {n}: Docs", "Leasekey {n}", "Fish Pond {n}", "Fish-Pond {n}x", "a{n}", "A {n}")
    names = [shapes[i % len(shapes)].format(n=i // len(shapes)) for i in range(count)]
    return [(f"p{i:05d}", name) for i, name in enumerate(names)]


def test_suggestions_match_every_pair_compared(pond):  # noqa: F811
    store = pond.srv.service.store
    active = _generated(240)
    with store._lock:
        conn = store.conn
        assert projects.suggestions(conn, active) == _brute_suggestions(active)
        assert projects.suggestions(conn, active[:40]) == _brute_suggestions(active[:40])
        assert len(_brute_suggestions(active[:40])) < projects.SUGGESTIONS_MAX
        assert len(projects.suggestions(conn, _generated(600))) == projects.SUGGESTIONS_MAX


def _timed_listing(pond, named):
    """projects.listing over `named` ((id, name)) inserted as projects: (listing, seconds)."""
    store = pond.srv.service.store
    rows = [(pid, name, name, None, 1, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00")
            for pid, name in named]
    with store._lock:
        store.conn.executemany(
            "INSERT INTO projects (id, name, first_name, merged_into, revision, created, updated)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        store.conn.commit()
        started = time.perf_counter()
        listing = projects.listing(store.conn)
        return listing, time.perf_counter() - started


def test_short_names_are_never_candidates():
    active = [("c", "C"), ("c-2", "C++"), ("ab", "ab"), ("ab-2", "AB: x"), ("acme", "Acme"), ("acme-2", "Acme: x")]
    assert set(projects.candidate_pairs(active)) == {("acme", "acme-2")}


def test_one_skeleton_group_of_2000_is_quick(pond):  # noqa: F811
    # Names are at most 60 characters: the i-th spells i in base 4 with ". , ; !" after "Acme".
    def name(i):
        marks = ""
        while True:
            marks, i = ".,;!"[i % 4] + marks, i // 4
            if i == 0:
                return "Acme" + marks
    names = [(f"p{i:05d}", name(i)) for i in range(2000)]
    assert len({skeleton(n) for _, n in names}) == 1 and len({n for _, n in names}) == 2000
    listing, elapsed = _timed_listing(pond, names)
    assert len(listing["suggestions"]) == projects.SUGGESTIONS_MAX
    assert elapsed < 0.5, elapsed


def test_a_prefix_chain_of_2000_is_quick(pond):  # noqa: F811
    # "Acme" starts all 1999 others, "Acme: 1" starts "Acme: 10"… and so on down the chain.
    names = [("p00000", "Acme")] + [(f"p{i:05d}", f"Acme: {i}") for i in range(1, 2000)]
    listing, elapsed = _timed_listing(pond, names)
    # Only "Acme" starts the others with a separator, and it is checked against 50 of them.
    assert len(listing["suggestions"]) == projects.PREFIX_MAX
    assert all(s["reason"] == "prefix" and s["projects"][0] == "p00000" for s in listing["suggestions"])
    assert elapsed < 0.5, elapsed


def test_a_listing_of_2000_projects_is_quick(pond):  # noqa: F811
    store = pond.srv.service.store
    rows = [(pid, name, name, None, 1, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00")
            for pid, name in _generated(2000)]
    with store._lock:
        store.conn.executemany(
            "INSERT INTO projects (id, name, first_name, merged_into, revision, created, updated)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        store.conn.commit()
        started = time.perf_counter()
        listing = projects.listing(store.conn)
        elapsed = time.perf_counter() - started
    assert len(listing["projects"]) == 2000
    assert len(listing["suggestions"]) == projects.SUGGESTIONS_MAX
    assert elapsed < 0.5, elapsed
