"""Who may read and change projects, in every admission mode: the four write routes
need the owner key or an approved device always, and `GET /projects` takes a device
or the Pond token, never an agent's own key. Every Pond advertises `projects`."""
from contextlib import contextmanager
import secrets
import time
from urllib.parse import urlsplit

import pytest

from mailbox import owner
from mailbox.tests.test_admission import claim, mint
from mailbox.tests.test_admission_scope import pond  # noqa: F401 — the fixture
from mailbox.tests.test_mac_migration import MAC, ORIGIN, migrate, seed
from mailbox.tests.test_owner import http_approved, req
from mailbox.tests.test_server import _running, call, post_ask

WRITES = ("rename", "merge", "unmerge", "move")
OWNER_KEY_REQUIRED = (403, {"error": "owner key required"})
DEVICE_REQUIRED = (403, {"error": "approved device required"})


def _setup(base_url, token):
    """An ask under Leasekey and one under Acme, posted with `token`; the Acme ask's id."""
    assert post_ask(base_url, token, project="Leasekey", ask="rotate the key for Leasekey")[0] == 201
    code, body = post_ask(base_url, token, project="Acme", ask="rotate the key for Acme")
    assert code == 201, body
    return body["item"]["id"]


def _write(route, acme_ask):
    """(method, path, body) of one owner write that succeeds on the setup above."""
    return {
        "rename": ("PATCH", "/projects/leasekey", {"revision": 1, "name": "Fish Pond"}),
        "merge": ("POST", "/projects/acme/merge", {"revision": 1, "into": "leasekey"}),
        "unmerge": ("POST", "/projects/acme/unmerge", {"revision": 1}),
        "move": ("POST", f"/asks/{acme_ask}/move", {"from": "acme", "to": "leasekey"}),
    }[route]


def _send(base_url, route, acme_ask, token, key=None):
    method, path, body = _write(route, acme_ask)
    return req(base_url, path, token, method=method, body=body, key=key)


def _listing(base_url, token, key=None):
    return req(base_url, "/projects", token, key=key)


@pytest.mark.parametrize("route", WRITES)
def test_legacy_token_alone_is_refused_and_the_owner_key_works(tmp_path, route):
    for running in _running(tmp_path):
        srv, base_url, token = running
        acme_ask = _setup(base_url, token)
        assert srv.service.owner_key_required() is False
        assert _send(base_url, route, acme_ask, token) == OWNER_KEY_REQUIRED
        secret, key_id = http_approved(srv, base_url, token)
        srv.service.request_enforcement(True, by=srv.service.store.get_owner_key(key_id))
        assert srv.service.owner_key_required() is True
        assert _send(base_url, route, acme_ask, token) == OWNER_KEY_REQUIRED
        before = _listing(base_url, token)[1]
        code, body = _send(base_url, route, acme_ask, token, key=secret)
        assert 200 <= code < 300, body
        if route != "unmerge":                      # undoing a merge that never happened writes nothing
            assert _listing(base_url, token)[1]["revision"] == before["revision"] + 1


def test_legacy_token_reads_projects(tmp_path):
    for running in _running(tmp_path):
        _, base_url, token = running
        _setup(base_url, token)
        code, body = _listing(base_url, token)
        assert code == 200 and [p["id"] for p in body["projects"]] == ["acme", "leasekey"]


@contextmanager
def _migrating(tmp_path):
    """A migrating Pond: the Mac adopted as a native device, and an approved agent.
    Yields (server, the Mac's secret, the agent's secret)."""
    mac, agent = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with contextmanager(_running)(tmp_path) as server:
        seed(server, MAC, mac)
        admission = server.srv.service.admission
        admission.arm(MAC, ORIGIN, [])
        assert migrate(server, server.token, mac)[0] == 200
        assert admission.mode == "migrating"
        pending = admission.claim(urlsplit(admission.invite(mac, "agent")["link"]).fragment,
                                  owner.key_hash(agent), "agent", "Builder")
        admission.decide(mac, pending["id"], "approve", pending["code"])
        yield server, mac, agent


@pytest.mark.parametrize("route", WRITES)
def test_migrating_agent_key_is_refused(tmp_path, route):
    with _migrating(tmp_path) as (server, mac, agent):
        acme_ask = _setup(server.base_url, agent)
        assert _send(server.base_url, route, acme_ask, agent) == DEVICE_REQUIRED
        assert _listing(server.base_url, agent) == DEVICE_REQUIRED
        assert _listing(server.base_url, mac)[1]["revision"] == 2   # two projects made, nothing changed


@pytest.mark.parametrize("route", WRITES)
def test_native_agent_is_refused_and_a_device_works(pond, route):  # noqa: F811
    acme_ask = _setup(pond.base_url, "agent-a")
    assert _send(pond.base_url, route, acme_ask, "agent-a") == DEVICE_REQUIRED
    assert _listing(pond.base_url, "agent-a") == DEVICE_REQUIRED
    code, body = _send(pond.base_url, route, acme_ask, "desktop")
    assert 200 <= code < 300, body
    assert _listing(pond.base_url, "desktop")[0] == 200


@pytest.mark.parametrize("mode", ["legacy", "migrating", "native"])
def test_features_list_projects(tmp_path, mode):
    if mode == "migrating":
        with _migrating(tmp_path) as (server, mac, _):
            code, body = call(server.base_url, "/version", token=mac)
            assert code == 200 and "projects" in body["features"], body
        return
    for running in _running(tmp_path, native=mode == "native"):
        if mode == "native":
            admission = running.srv.service.admission
            now = int(time.time())
            claim(admission, mint(admission, now=now), now=now)
        code, body = call(running.base_url, "/version", token=running.token or "desktop")
        assert code == 200 and "projects" in body["features"], body
