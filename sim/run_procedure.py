"""Run one of a target's COSMOS Script Runner procedures without the browser.

Starts `<TARGET>/procedures/<name>.py` through the Script Runner API, follows it to
the end, prints its log and exits 0 only when it completed without error. A
procedure that stops on an error is stopped, not left waiting for an operator.

    python -m sim.run_procedure SAT_CHIEF contact_pass
    python -m sim.run_procedure SAT_CHIEF fcs_table_load --env FCS_TABLE_VALUES={"WheelLimit":400}
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

from sim.cf_put import BUCKET, RUNTIME
from sim.cosmos_api import BASE, SCOPE, login

DONE = ("completed", "completed_errors", "stopped", "crashed", "killed")


def _request(token: str, method: str, path: str, body: object = None) -> Any:  # noqa: ANN401 - JSON
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{BASE}/script-api{path}{'&' if '?' in path else '?'}scope={SCOPE}",
        method=method,
        data=data,
        headers={"Authorization": token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode()
    try:
        return json.loads(text)
    except ValueError:
        return text


def start(token: str, target: str, name: str, env: dict[str, str]) -> str:
    """Start a procedure and return its running-script id."""
    environment = [{"key": k, "value": v} for k, v in env.items()]
    path = f"/scripts/{target}/procedures/{name}.py/run"
    return str(_request(token, "POST", path, {"environment": environment})).strip()


def follow(token: str, script_id: str, timeout: float) -> dict:
    """Poll a running script until it ends; stop it if it waits on an error."""
    end = time.monotonic() + timeout
    status: dict = {}
    while time.monotonic() < end:
        try:
            status = _request(token, "GET", f"/running-script/{script_id}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            time.sleep(1)
            continue
        state = status.get("state")
        if state in DONE:
            return status
        if state == "error":
            _request(token, "POST", f"/running-script/{script_id}/stop")
            status["state"] = "error"
            return status
        time.sleep(1)
    _request(token, "POST", f"/running-script/{script_id}/stop")
    status["state"] = "timeout"
    return status


def log_text(status: dict) -> str:
    """The script's saved log from the station's logs bucket, or an empty string."""
    key = status.get("log")
    if not key:
        return ""
    run = subprocess.run(
        [RUNTIME, "exec", BUCKET, "cat", f"/data/logs/{key}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return run.stdout


def main(argv: list[str] | None = None) -> int:
    """Run one procedure and return 0 when it completed cleanly."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target", help="COSMOS target, e.g. SAT_CHIEF")
    ap.add_argument("procedure", help="procedure name without .py, e.g. contact_pass")
    ap.add_argument("--env", action="append", default=[], help="KEY=VALUE for the script")
    ap.add_argument("--timeout", type=float, default=600.0, help="wall seconds to wait")
    args = ap.parse_args(argv)
    env = dict(item.split("=", 1) for item in args.env)
    token = login()
    script_id = start(token, args.target, args.procedure, env)
    print(f"started {args.target}/procedures/{args.procedure}.py as script {script_id}")
    status = follow(token, script_id, args.timeout)
    time.sleep(2)  # the log is saved as the script ends
    for row in _request(token, "GET", "/completed-scripts").get("items", []):
        if str(row.get("name")) == script_id:
            status = {**status, **row}
    text = log_text(status)
    if text:
        print(text.rstrip())
    for error in status.get("errors") or []:
        print(error.rstrip())
    state = status.get("state")
    print(f"{args.target} {args.procedure}: {state}")
    return 0 if state == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
