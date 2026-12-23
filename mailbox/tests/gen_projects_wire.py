"""Write projects-wire-vectors.json: what the Pond answers about projects (Pond 1.19.0,
feature `projects`), recorded from this Pond over loopback.

    python3 mailbox/tests/gen_projects_wire.py                            # check: exit 1 on a difference
    HOOK_CONFORMANCE_RECORD=1 python3 mailbox/tests/gen_projects_wire.py  # record the file again

The cases run in order against one fresh Pond on a temporary database, with the
Telegram fake, the pinned clock and the counting ids of gen_phone_vectors, so two runs
give the same bytes. Every request sends the Pond token and `X-Hook-Protocol: 6`; every
request but the `owner key required` case also sends an approved owner key. A case is

    {name, kind, request: {method, path, body}, status, body}

`kind` is `ask` (an answer carrying an item with `projectRef`), `projects` (the
listing: GET /projects, and what a rename or a merge answers) or `error`. Ask ids are
the pinned counting uuids; every ISO-8601 time in a body is {time}, except a revision's
`at`, kept because its hash covers it. The names are fixed samples ("Leasekey", "Acme",
"Acme — Site, Shop", "Café", "Cafe"). No file holds the Pond token or an owner key.
Hook keeps a copy as conformance/wire/projects-wire-vectors.json.
test_projects_wire_vectors holds the file to what this generator records today.
"""
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Optional

if __package__ in (None, ""):                       # run as a script: the repo root first,
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # before the stdlib `mailbox`

from mailbox.tests import gen_phone_vectors as phone  # noqa: E402

HERE = Path(__file__).parent
OUT = HERE / "projects-wire-vectors.json"
POND = "1.19.0"                                      # the release that brings `projects`
RECORD_ENV = "HOOK_CONFORMANCE_RECORD"

ASKS = (                                             # (project, ask): fixed sample asks
    ("Leasekey", "Rotate the Leasekey signing key"),
    ("Acme", "Renew the Acme certificate"),
    ("Café", "Order beans for the Café"),
    ("Cafe", "Fix the Cafe menu page"),
    ("Acme", "Close the old Acme ticket"),
)


def run(record: Callable[[dict], None]) -> None:
    """Play the scenario on a fresh pinned Pond, handing each recorded case to `record`."""
    with phone._pond() as pond:
        pond.approve(phone.PHONE_KEY, "Example Mac")

        def case(name: str, kind: str, method: str, path: str, body: Any = None, *, expect: int = 200,
                 error: Optional[str] = None, owner_key: bool = True) -> Any:
            status, answer = pond.send(method, path, body, key=phone.PHONE_KEY if owner_key else None)
            got = answer.get("error") if isinstance(answer, dict) else None
            if status != expect or got != error:
                raise SystemExit(f"gen_projects_wire: {name} answered {status} {answer}")
            record({"name": name, "kind": kind, "request": {"method": method, "path": path, "body": body},
                    "status": status, "body": phone._normal(answer, {})})
            return answer

        ids = []
        for project, ask in ASKS:
            pond.clock.advance(1)
            posted = pond.ok("POST", "/asks", {"project": project, "context": "personal", "ask": ask},
                             key=phone.PHONE_KEY)
            ids.append(posted["item"]["id"])
        leasekey, acme, _, cafe, closed = ids
        pond.clock.advance(1)
        pond.ok("POST", f"/asks/{closed}/resolve", {"verdict": "done", "actor": "owner"}, key=phone.PHONE_KEY)

        pond.clock.advance(1)
        case("rename", "projects", "PATCH", "/projects/leasekey", {"revision": 1, "name": "Acme — Site, Shop"})
        case("ask-after-rename", "ask", "GET", f"/asks/{leasekey}")
        pond.clock.advance(1)
        case("merge", "projects", "POST", "/projects/cafe-2/merge", {"revision": 1, "into": "cafe"})
        case("ask-after-merge", "ask", "GET", f"/asks/{cafe}")
        pond.clock.advance(1)
        case("move", "ask", "POST", f"/asks/{acme}/move", {"from": "acme", "to": "cafe"})
        case("ask-moved-event", "ask", "GET", f"/asks/{acme}")

        case("error-invalid-name", "error", "PATCH", "/projects/acme", {"revision": 1, "name": "Acme\nShop"},
             expect=400, error="invalid name")
        case("error-secret-like", "error", "PATCH", "/projects/acme",
             {"revision": 1, "name": "Acme sk-ant-example"}, expect=400, error="invalid name")
        case("error-name-in-use", "error", "PATCH", "/projects/acme", {"revision": 1, "name": "Cafe"},
             expect=409, error="name in use")
        case("error-project-changed", "error", "PATCH", "/projects/leasekey", {"revision": 1, "name": "Leasekey"},
             expect=409, error="project changed")
        case("error-ask-closed", "error", "POST", f"/asks/{closed}/move", {"from": "acme", "to": "cafe"},
             expect=409, error="ask is closed")
        case("error-owner-key-required", "error", "PATCH", "/projects/acme", {"revision": 1, "name": "Café"},
             expect=403, error="owner key required", owner_key=False)

        case("listing", "projects", "GET", "/projects")


def cases() -> list[dict]:
    recorded: list[dict] = []
    run(recorded.append)
    return recorded


def build() -> dict:
    return {"pond": POND, "cases": cases()}


def dump(doc: dict) -> str:
    text = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    if any(token in text for token in phone.TOKENS) or any(secret in text for secret in phone.SECRETS):
        raise SystemExit("gen_projects_wire: the transcript holds a token or an owner key")
    return text


def main() -> int:
    text = dump(build())
    if os.environ.get(RECORD_ENV) == "1":
        OUT.write_text(text, encoding="utf-8")
        print(f"wrote {OUT}")
        return 0
    if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
        print(f"gen_projects_wire: {OUT.name} differs from what the Pond answers today; "
              f"record it with {RECORD_ENV}=1", file=sys.stderr)
        return 1
    print(f"{OUT.name}: matches")
    return 0


if __name__ == "__main__":
    sys.exit(main())
