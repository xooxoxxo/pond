"""Upgrade and restart a synthetic Pond through the same HTTP routes clients use."""
from contextlib import contextmanager
import json
import secrets
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest

from mailbox import migrations, owner
from mailbox.admission import AdmissionError
from mailbox.store import OwnerKey
from mailbox.tests.test_migrations import _old_database, _old_insert, DOC
from mailbox.tests.test_server import _running, call, post_ask

ORIGIN = "https://pond.example"
MAC = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"


def migrate(server, bearer, key, pid=MAC):
    request = Request(server.base_url + "/admission/migrate",
                      data=json.dumps({"id": pid, "origin": ORIGIN}).encode(),
                      headers={"Authorization": "Bearer " + bearer, owner.KEY_HEADER: key,
                               "Content-Type": "application/json"})
    try:
        with urlopen(request) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)


def seed(server, pid, secret):
    date = "2025-02-03T00:00:00+00:00"
    server.srv.store.insert_enrollment(OwnerKey(pid, owner.key_hash(secret), "Mac", "approved",
                                             "000000", date, date, approved_at=date))


@pytest.mark.parametrize("schema", [3, 5, 6])
def test_finalize_after_admin_proof(tmp_path, schema):
    data = tmp_path / "data"
    data.mkdir()
    db = _old_database(data / "mailbox.db")
    ask_id = _old_insert(db, instructable=DOC, message_id=1)
    for step, statements in migrations._STEPS:
        if step <= schema:
            for ddl in statements:
                ddl(db) if callable(ddl) else db.execute(ddl)
    if schema == 6:
        db.execute("INSERT INTO admission_state(singleton, mode) VALUES (1, 'legacy')")
    db.execute(f"PRAGMA user_version={schema}")
    db.commit()
    db.close()
    run = contextmanager(_running)
    mac, other, agent = (secrets.token_urlsafe(32) for _ in range(3))
    with run(tmp_path) as server:
        seed(server, MAC, mac)
        seed(server, OTHER, other)
        legacy = server.token
        a = server.srv.service.admission
        assert migrate(server, legacy, mac)[0] == 409
        a.arm(MAC, ORIGIN, ["build-agent"])
        a.arm(MAC, ORIGIN, ["build-agent"])
        with pytest.raises(AdmissionError):
            a.arm(OTHER, ORIGIN, ["build-agent"])
    with run(tmp_path) as server:
        a = server.srv.service.admission
        assert call(server.base_url, "/version", token=legacy)[0] == 200
        assert migrate(server, legacy, other)[0] == 403
        assert migrate(server, mac, mac)[0] == 401
        assert migrate(server, legacy, mac)[1]["id"] == MAC
        assert migrate(server, legacy, mac)[1]["id"] == MAC
        with pytest.raises(AdmissionError):
            a.finalize()
        url = server.base_url
        assert call(url, "/asks", token=mac)[0] == 200
        _, posted = post_ask(url, legacy)
        assert call(url, "/asks/" + posted["item"]["id"] + "/reply", token=mac,
                    method="POST", body={"text":"Migration rehearsal"})[0] == 200
        invite = a.invite(mac, "agent")
        pending = a.claim(urlsplit(invite["link"]).fragment, owner.key_hash(agent), "agent", "Builder")
        assert call(url, "/admission/requests/" + pending["id"] + "/decision", token=mac, method="POST",
                    body={"code":pending["code"], "decision":"approve"})[0] == 200
        with pytest.raises(AdmissionError):
            a.finalize()
        assert call(url, "/asks", token=agent)[0] == 200
        a.ready("build-agent", pending["id"])
        a.finalize()
        a.finalize()
        assert call(url, "/version", token=legacy)[0] == 401
    with run(tmp_path, native=True) as server:
        assert server.srv.mailbox_token is None
        assert call(server.base_url, "/version", token=legacy)[0] == 401
        assert call(server.base_url, "/asks", token=mac)[0] == 200
        assert call(server.base_url, "/asks/" + ask_id, token=mac)[0] == 200
        a = server.srv.service.admission
        # The SSH operator uses the same local command as disaster recovery.
        from mailbox.admin import admission_command
        import os
        from unittest.mock import patch
        from contextlib import redirect_stdout
        from io import StringIO
        out = StringIO()
        with patch.dict(os.environ, {"MAILBOX_DATA_DIR": str(data), "MAILBOX_PUBLIC_ORIGIN": ORIGIN}), redirect_stdout(out):
            assert admission_command(["invite", "--recovery"]) == 0
        recovery = secrets.token_urlsafe(32)
        restored = a.claim(urlsplit(out.getvalue().strip()).fragment, owner.key_hash(recovery), "device", "Recovery")
        assert restored["role"] == "admin"
        assert call(server.base_url, "/asks", token=recovery)[0] == 200

def test_revoked_selection_cannot_adopt_or_continue_compatibility_proof(tmp_path):
    mac = secrets.token_urlsafe(32)
    with contextmanager(_running)(tmp_path) as server:
        seed(server, MAC, mac)
        a = server.srv.service.admission
        a.arm(MAC, ORIGIN, [])
        assert migrate(server, server.token, mac)[0] == 200
        server.srv.store.set_owner_key_status(MAC, "revoked")
        assert migrate(server, server.token, mac)[0] == 403
        assert call(server.base_url, "/asks", token=mac)[0] == 401
        with pytest.raises(AdmissionError):
            a.finalize()
        assert call(server.base_url, "/version", token=server.token)[0] == 200

def test_operator_can_correct_selection_and_recover_without_replacing_data(tmp_path):
    run = contextmanager(_running)
    mac, other = (secrets.token_urlsafe(32) for _ in range(2))
    with run(tmp_path) as server:
        seed(server, MAC, mac)
        seed(server, OTHER, other)
        a = server.srv.service.admission
        a.arm(MAC, ORIGIN, [])
        a.disarm(MAC)
        a.arm(MAC, ORIGIN, [])
        assert migrate(server, server.token, mac)[0] == 200
        with pytest.raises(AdmissionError):
            a.disarm(MAC)
        row = post_ask(server.base_url, server.token)[1]["item"]["id"]
        a.reselect(MAC, OTHER)
    with run(tmp_path) as server:
        a = server.srv.service.admission
        assert call(server.base_url, "/asks", token=mac)[0] == 401
        assert server.srv.service.owner_for(mac) is None
        assert migrate(server, server.token, other, OTHER)[1]["role"] == "admin"
        assert call(server.base_url, "/asks/" + row, token=other)[0] == 200
        with pytest.raises(AdmissionError):
            a.finalize()


def test_native_revoke_of_migrated_mac_also_revokes_legacy_owner_key(tmp_path):
    mac, phone = (secrets.token_urlsafe(32) for _ in range(2))
    with contextmanager(_running)(tmp_path) as server:
        seed(server, MAC, mac)
        a = server.srv.service.admission
        a.arm(MAC, ORIGIN, [])
        assert migrate(server, server.token, mac)[0] == 200
        pending = a.claim(urlsplit(a.invite(mac, "device")["link"]).fragment,
                          owner.key_hash(phone), "device", "Phone")
        a.decide(mac, pending["id"], "approve", pending["code"])
        a.me(phone)
        a.revoke(phone, MAC)
        assert server.srv.service.owner_for(mac) is None
