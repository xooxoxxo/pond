"""Pond admin commands, run inside the container (no token, no network):

    docker compose exec -T mailbox python3 -m mailbox.admin corrections on|off|status
    docker compose exec -T mailbox python3 -m mailbox.admin appends on|off|status
    docker compose exec -T mailbox python3 -m mailbox.admin docs on|off|status
    docker compose exec -T mailbox python3 -m mailbox.admin projects rehearse [--db PATH]

`corrections` opens or closes POST /asks/{id}/amend (the `corrections_enabled`
setting). Off is the default: the Pond refuses every amend with 409 corrections
not enabled. Turning it off again keeps every revision already stored.

`appends` opens or closes POST /asks/{id}/append (Pond 1.9.0). On is the default;
off sets `appends_disabled` and the Pond refuses every append with 409 appends not
enabled. Corrections and appends are separate switches.

`docs` opens or closes documents on asks (Pond 1.10.0, the `docs_enabled` setting):
the `docs` request member and `doc` in an instructable. Off is the default: the Pond
refuses every post that has either (a `doc: null` too) with 409 documents not enabled,
and every amend or append that has a `docs` member or a `doc` the ask does not already
hold. An ask posted with documents while it was on can still be corrected and added to
while it keeps only those documents. A Hook bug that has either is refused too (a bug
never takes documents). Turning it off keeps every document already stored, and they
can still be read and released. Documents are kept until released, or until 7 days
after the ask is closed, whichever comes first; a reopened ask keeps its documents while
it is open. The expiry runs with the switch on or off. From Pond 1.12.0 the Pond keeps
at most 268,435,456 bytes (256 MiB) of document text in all, each stored text counted
once; a request whose new texts would go over it is refused with 409 document store
full, and releasing or expiring texts frees room. `docs status` also prints how many
are stored, their bytes in all with the limit, and the keep time.

`projects rehearse` (Pond 1.19.0) prints what the update's project backfill will do,
without writing: how many names were posted, how many projects there will be, which
names join into one project and which spelling it shows, which names are shortened,
and pairs that look alike (only suggested, never joined by themselves). It reads
`--db PATH`, else `$MAILBOX_DATA_DIR/mailbox.db`, through a read-only connection,
so it runs on a copy of an older database before the update (copy `mailbox.db` with
its `-wal` and `-shm`, or use a `maintenance snapshot`; a copy without a `-wal` is
opened as immutable). Names print with control characters escaped, cut at 120. On a database already
updated it reads the stored projects and lists their joined spellings.
"""
import os
import sys
import json
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from mailbox.admission import Admission, AdmissionError
from mailbox import docs as documents
from mailbox import maintenance
from mailbox import projects
import sqlite3
from mailbox.docs import DOCS_KEEP_DAYS
from mailbox.service import SETTING_APPENDS_DISABLED, SETTING_CORRECTIONS, SETTING_DOCS
from mailbox.store import Store

USAGE = ("usage: python3 -m mailbox.admin corrections on|off|status\n"
         "       python3 -m mailbox.admin appends on|off|status\n"
         "       python3 -m mailbox.admin docs on|off|status\n"
         "       python3 -m mailbox.admin projects rehearse [--db PATH]")


def projects_command(args):
    """`projects rehearse [--db PATH]`: print what the update's project backfill would
    do, reading a read-only connection (never `Store.open`, which migrates)."""
    if args not in (["rehearse"],) and not (len(args) == 3 and args[:2] == ["rehearse", "--db"]):
        print(USAGE, file=sys.stderr)
        return 2
    path = Path(args[2]) if len(args) == 3 else Path(os.environ.get("MAILBOX_DATA_DIR", "/data")) / "mailbox.db"
    if not path.is_file():
        print(f"No database at {path}", file=sys.stderr)
        return 1
    try:
        # A copy made without its -wal file opens only as immutable (nothing to replay,
        # and no -shm can be made beside it read-only).
        wal = path.with_name(path.name + "-wal")
        mode = "ro" if wal.exists() else "ro&immutable=1"
        conn = sqlite3.connect(f"file:{quote(str(path))}?mode={mode}", uri=True)
        try:
            lines = projects.rehearse(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f"Could not read {path} ({type(exc).__name__})", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


def admission_command(args):
    replacing = len(args) == 4 and args[:3] == ["invite", "--recovery", "--replace"]
    arming = len(args) >= 3 and args[0] == "arm" and (
        args[2:] == ["--mac-only"] or (args[2] == "--clients" and len(args) > 3))
    disarm = len(args) == 2 and args[0] == "disarm"
    reselect = len(args) == 3 and args[0] == "reselect"
    ready = len(args) == 3 and args[0] == "ready"
    if not (arming or ready or disarm or reselect or replacing or args in (["devices"], ["invite", "--first"],
            ["invite", "--recovery"], ["migration-status"], ["finalize"])):
        print("usage: admission devices | invite --first | invite --recovery [--replace ID] | "
              "arm OWNER_ID (--clients NAME... | --mac-only) | ready NAME PRINCIPAL_ID | disarm OWNER_ID | reselect OLD_ID NEW_ID | migration-status | finalize",
              file=sys.stderr)
        return 2
    store = Store(Path(os.environ.get("MAILBOX_DATA_DIR", "/data")) / "mailbox.db")
    old_mask = os.umask(0o077)
    try:
        if installation := os.environ.get("POND_INSTALL_ID"):
            maintenance.bound_identity(store.db_path.parent, installation)
        store.open()
        admission = Admission(store)
        if arming:
            admission.arm(args[1], os.environ.get("MAILBOX_PUBLIC_ORIGIN"), args[3:])
        elif disarm:
            admission.disarm(args[1])
        elif reselect:
            admission.reselect(args[1], args[2])
        elif ready:
            admission.ready(args[1], args[2])
        elif args == ["migration-status"]:
            print(json.dumps(admission.migration_status()))
        elif args == ["finalize"]:
            admission.finalize()
        elif args == ["devices"]:
            print(json.dumps(admission.operator_devices()))
        else:
            grant = admission.operator_invite(args[1][2:], os.environ.get("MAILBOX_PUBLIC_ORIGIN"),
                                              replace_id=args[3] if replacing else None)
            print(grant["link"])
        return 0
    except AdmissionError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        store.close()
        os.umask(old_mask)


def main(argv: Optional[list[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["status", "--json"]:
        try:
            print(json.dumps(maintenance.status(Path(os.environ.get("MAILBOX_DATA_DIR", "/data")))))
        except (OSError, ValueError, sqlite3.Error):
            print("Could not read managed Pond status", file=sys.stderr)
            return 1
        return 0
    if args[:1] == ["maintenance"]:
        try:
            result = maintenance.command(args[1:], Path(os.environ.get("MAILBOX_DATA_DIR", "/data")),
                                         Path(os.environ.get("MAILBOX_BACKUP_DIR", "/backups")))
        except (ValueError, OSError, sqlite3.Error, KeyError) as exc:
            print(f"Recovery command failed ({type(exc).__name__})", file=sys.stderr)
            return 1
        print(json.dumps(result))
        return 0
    if args[:1] == ["admission"]:
        return admission_command(args[1:])
    if args[:1] == ["projects"]:
        return projects_command(args[1:])
    if len(args) != 2 or args[0] not in ("corrections", "appends", "docs") or args[1] not in ("on", "off", "status"):
        print(USAGE, file=sys.stderr)
        return 2
    store = Store(Path(os.environ.get("MAILBOX_DATA_DIR", "/data")) / "mailbox.db")
    store.open()
    totals = None
    try:
        if args[0] == "docs" and args[1] == "status":
            totals = store.doc_totals()
        if args[0] in ("corrections", "docs"):
            setting = SETTING_CORRECTIONS if args[0] == "corrections" else SETTING_DOCS
            if args[1] == "on":
                store.set_setting(setting, "1")
            elif args[1] == "off":
                store.delete_setting(setting)
            enabled = store.get_setting(setting) == "1"
        else:
            if args[1] == "on":
                store.delete_setting(SETTING_APPENDS_DISABLED)
            elif args[1] == "off":
                store.set_setting(SETTING_APPENDS_DISABLED, "1")
            enabled = store.get_setting(SETTING_APPENDS_DISABLED) != "1"
    finally:
        store.close()
    print(f"{args[0]}: {'on' if enabled else 'off'}")
    if totals is not None:
        print(f"docs stored: {totals[0]} ({totals[1]} of {documents.MAX_STORE_BYTES} bytes)")
        print(f"docs kept: until released, or {DOCS_KEEP_DAYS} days after the ask is closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
