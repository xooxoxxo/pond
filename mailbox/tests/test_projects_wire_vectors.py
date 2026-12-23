"""projects-wire-vectors.json is what gen_projects_wire records from the Pond today,
and every case's answer is what a live request answers on the same fixed setup."""
import json

from mailbox.tests import gen_projects_wire as gen


def test_wire_vectors_file_is_generated():
    assert gen.OUT.read_text(encoding="utf-8") == gen.dump(gen.build())
    doc = json.loads(gen.OUT.read_text(encoding="utf-8"))
    assert doc["pond"] == "1.19.0"
    assert doc["cases"] == gen.cases()


def test_every_case_matches_a_live_request():
    recorded = {case["name"]: case for case in json.loads(gen.OUT.read_text(encoding="utf-8"))["cases"]}
    seen = []

    def check(case):
        seen.append(case["name"])
        assert case == recorded[case["name"]], case["name"]

    gen.run(check)
    assert seen == list(recorded)


def test_the_cases_cover_every_kind_and_error():
    cases = gen.cases()
    kinds = {case["kind"] for case in cases}
    assert kinds == {"ask", "projects", "error"}
    errors = {(case["status"], case["body"]["error"]) for case in cases if case["kind"] == "error"}
    assert errors == {(400, "invalid name"), (409, "name in use"), (409, "project changed"),
                      (409, "ask is closed"), (403, "owner key required")}
    details = [case["body"].get("details") for case in cases if case["body"].get("error") == "invalid name"]
    assert ["name: secret-like value"] in details and len(details) == 2
    asks = [case for case in cases if case["kind"] == "ask"]
    assert all("projectRef" in case["body"]["item"] for case in asks)
    assert any(e["kind"] == "moved" for case in asks for e in case["body"].get("events", []))
    listing = next(case["body"] for case in cases if case["request"]["path"] == "/projects")
    assert any(p["mergedInto"] for p in listing["projects"]) and listing["suggestions"]


def test_the_file_holds_no_token_or_owner_key():
    text = gen.OUT.read_text(encoding="utf-8")
    for secret in gen.phone.SECRETS:
        assert secret not in text
