"""Ground-side CFDP PUT: upload a file to a spacecraft's /cf via its COSMOS CFDP engine.

The vehicle is ``ORRERY_CF_VEHICLE`` (default ``chief``); its engine is ``CFDP_<NAME>``
on the interface ``CFDP_<NAME>_INT`` (``sim.fleet.cfdp_route``).

Checks the destination against the flight filesystem limits before sending, and
requires a clean Transaction-Finished plus a matching byte count.

usage: python -m sim.cf_put --refuses | --name PATH | --dial | --put LOCAL DEST
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from codegen.eds_model import Constants
from sim.cosmos_api import BASE, SCOPE, login, rpc
from sim.fleet import Vehicle, cfdp_route, sat_target, truth_target

#: The vehicle whose CF a PUT reaches.
VEHICLE = os.environ.get("ORRERY_CF_VEHICLE", "chief")
ROUTE = cfdp_route(Vehicle(VEHICLE, 0, sat_target(VEHICLE), truth_target(sat_target(VEHICLE))))
#: The spacecraft's CFDP entity id.
ENTITY = ROUTE.entity
#: The COSMOS CFDP interface that connects to the flight ``cf_tcp``.
INTERFACE = ROUTE.interface
#: The engine's route under the COSMOS API (``/cfdp-chief``).
PREFIX = ROUTE.prefix
#: Staging location for PUT sources: the engines' ``root_path`` (sim.cosmos_ground
#: CFDP_ROOT), the only prefix Script Runner's bucket user can write.
BUCKET = os.environ.get("ORRERY_BUCKET_CONTAINER", "cosmos-openc3-buckets-1")
BUCKET_DIR = os.environ.get("ORRERY_BUCKET_DIR", "/data/config/DEFAULT/targets_modified/CFDP/tmp")
RUNTIME = os.environ.get("ORRERY_RUNTIME", "docker")
#: The engine-relative prefix a PUT source key starts with.
STAGE_PREFIX = "DEFAULT/targets_modified/CFDP/tmp"
#: Volumes a ground PUT may target.
SANCTIONED_VOLUMES = ("/cf",)

CONFIG_XML = (
    Path(__file__).resolve().parent.parent / "cfs_mission/mission/orrery_defs/eds/config.xml"
)


class CfPutError(Exception):
    """The ground refused to send the PUT; nothing was transmitted."""


class SpacecraftRefused(Exception):
    """The transfer failed on the spacecraft side or never finished."""


@dataclass(frozen=True)
class NameRules:
    """Flight filesystem name and path length limits."""

    max_file_len: int
    max_path_len: int

    @property
    def max_file_name(self) -> int:
        """Longest file name allowed (the buffer includes the NUL)."""
        return self.max_file_len - 1

    @property
    def max_path(self) -> int:
        """Longest virtual path allowed."""
        return self.max_path_len - 1


def name_rules(config: Path = CONFIG_XML) -> NameRules:
    """Length limits from the mission EDS config, the same defines CF is compiled with."""
    constants = Constants()
    constants.load_mission_file(config)
    return NameRules(
        max_file_len=int(constants.value_text("CFE_MISSION/CORE_API_MAX_FILE_LEN")),
        max_path_len=int(constants.value_text("CFE_MISSION/CORE_API_MAX_PATH_LEN")),
    )


def check_destination(dest: str, rules: NameRules | None = None) -> str:
    """Return ``dest`` if it is a valid flight destination, else raise CfPutError.

    An over-long name transfers completely and is then discarded by CF (``error=-104``).
    """
    rules = rules or name_rules()
    if not dest.startswith("/"):
        raise CfPutError(f"{dest!r}: a destination must be absolute (CF joins dest_dir + name)")
    parts = [part for part in dest.split("/") if part]
    volume = "/" + parts[0] if parts else "/"
    if volume not in SANCTIONED_VOLUMES:
        raise CfPutError(
            f"{dest!r}: volume {volume} is not one of {SANCTIONED_VOLUMES} - the spacecraft WILL "
            "store anywhere OSAL mounts, so the ground is the only one who can say no"
        )
    basename = parts[-1] if parts else ""
    if dest.endswith("/") or len(parts) < 2 or not basename:
        raise CfPutError(f"{dest!r}: names a directory, and CF moves to a file")
    if len(parts) > 2:
        raise CfPutError(
            f"{dest!r}: mission files live flat in {volume}/ - a nested destination is one the "
            "mission has never flown, and the one flight that tried it (a directory that did "
            "not exist) was accepted at metadata time and then simply died"
        )
    if len(dest) > rules.max_path:
        # same order as OS_TranslatePath: whole path before the file name
        raise CfPutError(
            f"{dest!r} is {len(dest)} characters; the spacecraft keeps {rules.max_path} "
            f"(OS_MAX_PATH_LEN {rules.max_path_len}): OS_FS_ERR_PATH_TOO_LONG"
        )
    if len(basename) > rules.max_file_name:
        raise CfPutError(
            f"{basename!r} is {len(basename)} characters; the spacecraft keeps "
            f"{rules.max_file_name} (OS_MAX_FILE_NAME {rules.max_file_len}). A longer name "
            "arrives complete and is then thrown away: 'cannot move file ..., error=-104'"
        )
    return dest


#: A bucket key name: letters, digits, ``.``, ``_`` and ``-``, not starting with ``.`` or ``-``.
_STAGE_KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")


def check_stage_key(name: str) -> str:
    """Return ``name`` if it is a single plain bucket key name, else raise CfPutError."""
    if not _STAGE_KEY.fullmatch(name):
        raise CfPutError(
            f"{name!r} is not a single bucket key name under {STAGE_PREFIX}/ "
            "(allowed: letters, digits, '.', '_', '-'; no leading '.' or '-')"
        )
    return name


# --------------------------------------------------------------------------- #
# COSMOS CFDP microservice: scope in the query string, token in a header      #
# --------------------------------------------------------------------------- #


def _cfdp_reply(raw: bytes) -> object:
    """Decode a CFDP microservice body as JSON, falling back to plain text.

    ``subscribe`` and ``POST put`` return bare ids that are not JSON.
    """
    text = raw.decode().strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _cfdp_get(token: str, path: str, **params: object) -> object:
    """One CFDP microservice GET."""
    query = urllib.parse.urlencode({"scope": SCOPE, **params})
    req = urllib.request.Request(
        f"{BASE}{path}?{query}", method="GET", headers={"Authorization": token}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return _cfdp_reply(resp.read())


def _cfdp_post(token: str, path: str, body: dict[str, object]) -> object:
    """One CFDP microservice POST."""
    query = urllib.parse.urlencode({"scope": SCOPE})
    req = urllib.request.Request(
        f"{BASE}{path}?{query}",
        method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": token},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return _cfdp_reply(resp.read())


def interface_state(token: str) -> str:
    """The CFDP interface's state, read from ``get_all_interface_info``."""
    info = rpc(token, "get_all_interface_info")
    rows = info if isinstance(info, list) else []
    for row in rows:
        if isinstance(row, list) and row and row[0] == INTERFACE:
            return str(row[1]) if len(row) > 1 else "UNKNOWN"
    return "UNKNOWN"


def dial(token: str, timeout: float = 60.0) -> str:
    """Connect the CFDP interface if needed and return its state as COSMOS reports it.

    Disconnects first, since an interface stuck in ATTEMPTING ignores a plain connect.
    """
    state = interface_state(token)
    if state == "CONNECTED":
        return state
    try:
        rpc(token, "disconnect_interface", INTERFACE)
    except Exception:  # already disconnected
        pass
    rpc(token, "connect_interface", INTERFACE)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = interface_state(token)
        if state == "CONNECTED":
            return state
        time.sleep(1.0)
    return state


def stage(name: str, data: bytes) -> str:
    """Write bytes into the CFDP staging bucket and return the source key.

    Writes through the bucket container with ``exec``, since the gateway's bucket proxy
    needs signed S3 requests.
    """
    check_stage_key(name)
    probe = subprocess.run(
        [RUNTIME, "exec", BUCKET, "mkdir", "-p", BUCKET_DIR],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        raise CfPutError(
            f"the station's bucket container {BUCKET!r} is not reachable via {RUNTIME!r}: "
            f"{probe.stderr.strip()[:160] or 'no output'} - is the COSMOS stack up?"
        )
    write = subprocess.run(
        [RUNTIME, "exec", "-i", BUCKET, "dd", f"of={BUCKET_DIR}/{name}", "status=none"],
        input=data,
        capture_output=True,
        check=False,
    )
    if write.returncode != 0:
        raise CfPutError(f"staging {name!r} in the config bucket failed (rc={write.returncode})")
    return f"{STAGE_PREFIX}/{name}"


def unstage(name: str) -> None:
    """Remove a staged file from the bucket, ignoring failures."""
    check_stage_key(name)
    subprocess.run(
        [RUNTIME, "exec", BUCKET, "rm", "-f", f"{BUCKET_DIR}/{name}"],
        capture_output=True,
        check=False,
    )


def cursor(token: str) -> str:
    """The current indication stream id, to pass as ``continuation``."""
    return str(_cfdp_get(token, f"{PREFIX}/subscribe"))


def page_records(reply: object) -> list[dict[str, object]]:
    """The record dicts on one CFDP page."""
    if isinstance(reply, list):
        return [item for item in reply if isinstance(item, dict)]
    if isinstance(reply, dict):
        for key in ("indications", "transactions", "result"):
            raw = reply.get(key)
            if isinstance(raw, list):
                return [item for item in raw if isinstance(item, dict)]
    return []


def page_continuation(reply: object, fallback: str) -> str:
    """The page's ``continuation`` cursor, or ``fallback``."""
    if isinstance(reply, dict):
        value = reply.get("continuation")
        if isinstance(value, str) and value:
            return value
    return fallback


def poll_indications(token: str, since: str) -> tuple[list[dict[str, object]], str]:
    """One page of indications newer than ``since``, plus the next cursor.

    The server ignores unknown parameters, so a misspelled ``continuation`` silently
    returns the stream from the start.
    """
    reply = _cfdp_get(token, f"{PREFIX}/indications", continuation=since, limit=1000)
    return page_records(reply), page_continuation(reply, since)


def indications(token: str, since: str, limit: int = 50) -> list[dict[str, object]]:
    """Indications posted after ``since``, oldest first, over as many pages as exist."""
    page = since
    found: list[dict[str, object]] = []
    for _ in range(limit):
        records, nxt = poll_indications(token, page)
        if not records:
            break
        found.extend(records)
        if nxt == page:
            break  # cursor did not advance
        page = nxt
    return found


def transaction_log(token: str) -> list[dict[str, object]]:
    """The engine's transaction records, including finished ones (``active=false``)."""
    return page_records(_cfdp_get(token, f"{PREFIX}/transactions", active="false"))


def transaction_row(token: str, txn: str) -> dict[str, object] | None:
    """The engine's record of one transaction, or None."""
    for row in transaction_log(token):
        if txn in (row.get("id"), row.get("transaction_id")):
            return row
    return None


def is_good(finished: dict[str, object]) -> bool:
    """True when condition, file status and delivery code all report success."""
    return (
        finished.get("condition_code") == "NO_ERROR"
        and finished.get("file_status") == "FILESTORE_SUCCESS"
        and finished.get("delivery_code") == "DATA_COMPLETE"
    )


def shipped(row: dict[str, object] | None, size: int) -> bool:
    """True when the transaction's byte count equals ``size``.

    An unreadable source still finishes as success with ``progress: 0`` and an empty file.
    """
    return row is not None and row.get("progress") == size


def wait_for(
    token: str,
    txn: str,
    since: str,
    timeout: float = 120.0,
    expect_bytes: int | None = None,
) -> dict[str, object]:
    """Wait for ``Transaction-Finished`` for ``txn``; raise SpacecraftRefused unless it succeeded.

    ``expect_bytes`` also checks the transfer size (see :func:`shipped`).
    """
    deadline = time.monotonic() + timeout
    page = since
    seen: list[dict[str, object]] = []
    finished: dict[str, object] | None = None
    other: list[str] = []
    while time.monotonic() < deadline and finished is None:
        records, page = poll_indications(token, page)
        for update in records:
            seen.append(update)
            if update.get("indication_type") != "Transaction-Finished":
                continue
            if update.get("transaction_id") == txn:
                finished = update
            else:
                other.append(str(update.get("transaction_id")))
        if finished is None:
            time.sleep(0.25)
    if finished is None:
        raise SpacecraftRefused(
            f"transaction {txn}: no Transaction-Finished within {timeout:.0f} s "
            f"(other transactions finished: {other or 'none'}; indications seen: "
            + json.dumps([u.get("indication_type") for u in seen])
            + ")"
        )
    if not is_good(finished):
        raise SpacecraftRefused(
            f"transaction {txn} finished as condition={finished.get('condition_code')} "
            f"file={finished.get('file_status')} delivery={finished.get('delivery_code')}"
        )
    if expect_bytes is not None:
        row = transaction_row(token, txn)
        if not shipped(row, expect_bytes):
            raise SpacecraftRefused(
                f"transaction {txn} moved {row.get('progress') if row else 'no'} bytes of "
                f"{expect_bytes}: the result is clean and the file is not the file. A source "
                f"the engine cannot open ships empty and reports DATA_COMPLETE - log row "
                + json.dumps(row, sort_keys=True)
            )
    return finished


def put(
    local: Path,
    dest: str,
    token: str | None = None,
    *,
    stage_name: str | None = None,
    wait: bool = True,
    timeout: float = 120.0,
    keep_staged: bool = False,
) -> dict[str, object]:
    """Upload ``local`` to the flight path ``dest`` and return the finished indication."""
    rules = name_rules()
    check_destination(dest, rules)
    data = local.read_bytes()
    if len(data) == 0:
        raise CfPutError(f"{local}: a zero-length file is not a table image")
    token = token or login()
    name = check_stage_key(stage_name or local.name)
    # Pass the bare name: the engine resolves it against its staging directory, and a
    # prefixed key is unreadable and ships an empty file.
    stage(name, data)
    try:
        if dial(token) != "CONNECTED":
            raise SpacecraftRefused(
                f"{INTERFACE} is not CONNECTED: the spacecraft's cf_tcp is not answering"
            )
        before = cursor(token)
        txn = str(
            _cfdp_post(
                token,
                f"{PREFIX}/put",
                {
                    "destination_entity_id": ENTITY,
                    "source_file_name": name,
                    "destination_file_name": dest,
                    "transmission_mode": "ACKNOWLEDGED",
                },
            )
        )
        if "refused" in txn.lower():
            raise SpacecraftRefused(f"the station refused the PUT: {txn}")
        if not wait:
            return {"transaction_id": txn}
        return wait_for(token, txn, before, timeout, expect_bytes=len(data))
    finally:
        if not keep_staged:
            unstage(name)


# --------------------------------------------------------------------------- #
# destination checks, runnable without COSMOS                                 #
# --------------------------------------------------------------------------- #

#: (destination, expected outcome) for :func:`refusal_demo`.
REFUSAL_CASES: tuple[tuple[str, str], ...] = (
    ("/cf/sc_ats_tbl1.tbl", "ok"),
    ("/cf/" + "x" * 15 + ".tbl", "ok"),  # exactly at the 19-character limit
    ("/cf/" + "x" * 16 + ".tbl", "name"),  # 20 characters: CF error -104
    ("/cf/nested/dir/x.tbl", "nested"),
    ("/ram/x.tbl", "volume"),  # flight would accept it; the ground refuses
    ("cf/x.tbl", "absolute"),
    ("/cf/", "basename"),
    ("/cf/" + "y" * 60, "path"),  # path length is checked before name length
)


def refusal_result(dest: str, rules: NameRules | None = None) -> str:
    """'ok' or the name of the rule ``dest`` breaks, using :func:`check_destination`."""
    try:
        check_destination(dest, rules)
    except CfPutError as exc:
        text = str(exc)
        for tag, needle in (
            ("absolute", "must be absolute"),
            ("volume", "is not one of"),
            ("basename", "names a directory"),
            ("nested", "live flat in"),
            ("path", "OS_MAX_PATH_LEN"),
            ("name", "the spacecraft keeps"),
        ):
            if needle in text:
                return tag
        return f"unreadable refusal: {text}"
    return "ok"


def refusal_demo() -> int:
    """Print each case in REFUSAL_CASES with its result; returns 0 only if all match."""
    rules = name_rules()
    print(
        f"name rules from {CONFIG_XML.name}: OS file length {rules.max_file_len} "
        f"(keep {rules.max_file_name}), path length {rules.max_path_len} (keep {rules.max_path})"
    )
    failed = 0
    for dest, want in REFUSAL_CASES:
        got = refusal_result(dest, rules)
        ok = got == want
        failed += 0 if ok else 1
        basename = dest.rsplit("/", 1)[-1]
        print(
            f"{'ok  ' if ok else 'FAIL'} {dest[:46]:<46} name={len(basename):<3} want {want:<9} "
            f"got {got}"
        )
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    """CLI modes: --refuses, --name PATH, --dial, --put <local> <dest>."""
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "--refuses":
        return refusal_demo()
    if argv[0] == "--dial":
        # COSMOS's view only; the flight side logs "cfdp engine connected" separately.
        state = dial(login())
        print(f"{INTERFACE}: {state}")
        return 0 if state == "CONNECTED" else 1
    if argv[0] == "--name":
        if len(argv) != 2:
            print("--name wants one path", file=sys.stderr)
            return 2
        result = refusal_result(argv[1])
        print(f"{argv[1]}: {result}")
        return 0 if result == "ok" else 1
    if argv[0] == "--put":
        if len(argv) != 3:
            print("--put wants <local-file> <spacecraft-destination>", file=sys.stderr)
            return 2
        try:
            result = put(Path(argv[1]), argv[2])
        except (CfPutError, SpacecraftRefused) as exc:
            print(f"PUT refused: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0
    print(f"unknown mode {argv[0]!r}; try --help", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
