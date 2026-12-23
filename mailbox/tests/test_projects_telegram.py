"""Telegram shows the project's name now: a new message and every edit use the
renamed or merged-into project's name; buttons still work by ask id."""
from mailbox.tests.test_owner import tap
from mailbox.tests.test_projects_wire import _ask, _sql, pond  # noqa: F401 — the fixture
from mailbox.tests.test_server import call, post_ask


def _fake(pond):
    return pond.srv.service.telegram


def test_a_new_message_uses_the_current_name(pond):  # noqa: F811
    _ask(pond, "Leasekey")
    _sql(pond, "UPDATE projects SET name = 'Lease Key' WHERE id = 'leasekey'")
    code, body = post_ask(pond.base_url, "agent-a", project="leasekey", ask="Rotate the staging key")
    assert code == 201, body
    text = _fake(pond).sent_messages[-1]["text"]
    assert "<b>Lease Key</b>" in text
    assert "leasekey" not in text


def test_a_new_project_shows_the_posted_name(pond):  # noqa: F811
    _ask(pond, "Fish Pond")
    assert "<b>Fish Pond</b>" in _fake(pond).sent_messages[-1]["text"]


def test_an_edit_uses_the_current_name(pond):  # noqa: F811
    item_id = _ask(pond, "Leasekey")["item"]["id"]
    _sql(pond, "UPDATE projects SET name = 'Lease Key' WHERE id = 'leasekey'")
    code, body = call(pond.base_url, f"/asks/{item_id}/ack", token="agent-a", method="POST", body={})
    assert code == 200, body
    edited = _fake(pond).edited_messages[-1]["text"]
    assert "<b>Lease Key</b>" in edited
    assert "<b>Leasekey</b>" not in edited


def test_an_alert_edit_uses_the_current_name(pond):  # noqa: F811
    service = pond.srv.service
    service.telegram_mode = "alert"
    item_id = _ask(pond, "Leasekey")["item"]["id"]
    _sql(pond, "UPDATE projects SET name = 'Lease Key' WHERE id = 'leasekey'")
    code, body = call(pond.base_url, f"/asks/{item_id}/resolve", token="desktop", method="POST",
                      body={"verdict": "done"})
    assert code == 200, body
    edited = _fake(pond).edited_messages[-1]["text"]
    assert "<b>Lease Key</b>" in edited and edited.endswith("\nDone")


def test_buttons_work_by_ask_id_after_a_merge(pond):  # noqa: F811
    service = pond.srv.service
    _ask(pond, "Acme")
    item_id = _ask(pond, "Fish Pond")["item"]["id"]
    message_id = len(_fake(pond).sent_messages)
    _sql(pond, "UPDATE projects SET merged_into = 'acme' WHERE id = 'fish-pond'")
    tap(service, f"d:{item_id}:1", message_id=message_id)
    assert service.store.get_item(item_id).status == "done"
