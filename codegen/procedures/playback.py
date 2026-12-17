"""Playback: close the recorder's files and send every closed file to the ground.

Environment (Script Runner "Environment"):
  PLAYBACK_CLASS   CFDP class, 1 or 2 (default 2)

DS closes its open files, which moves them from /cf/rec/ to /cf/down/; CF then plays
/cf/down/ back to the ground station and deletes each file it delivers. The ground
keeps the files with the flight record, and `control recorded` decodes them.
"""

import os

from openc3.script import cmd, tlm, wait, wait_check  # ty: ignore[missing-module-member]

TARGET = "SAT_CHIEF"
# begin generated: per-vehicle CFDP route, tables, pointing modes, payload targets
GROUND_ENTITY = 23
# end generated
TIMEOUT_S = 30.0
#: DS function code of CLOSE_ALL.
DS_CLOSE_ALL = 18


def say(msg: str) -> None:
    """Print one line to the Script Runner log."""
    print(f"[{TARGET}] {msg}", flush=True)


def main() -> None:
    """Close the recorder's files, then play back /cf/down/."""
    cfdp_class = int(os.environ.get("PLAYBACK_CLASS", "2") or 2)
    if cfdp_class not in (1, 2):
        raise RuntimeError(f"PLAYBACK_CLASS {cfdp_class} is not 1 or 2")
    accepted = int(tlm(f"{TARGET} DS_HK_TLM CMD_ACCEPTED_COUNTER"))
    cmd(TARGET, "DS_CMD", {"FUNCCODE": DS_CLOSE_ALL})
    wait_check(f"{TARGET} DS_HK_TLM CMD_ACCEPTED_COUNTER > {accepted}", TIMEOUT_S)
    say("recorder files closed")
    wait(2.0)
    cmd(
        TARGET,
        "CF_PLAYBACK_DIR",
        {
            "CFDP_CLASS": cfdp_class - 1,
            "KEEP": 0,
            "CHAN_NUM": 0,
            "PRIORITY": 1,
            "DEST_ID": GROUND_ENTITY,
            "SRC_FILENAME": "/cf/down/",
            "DST_FILENAME": "rec/",
        },
    )
    say(f"playing back /cf/down/, class {cfdp_class}")


main()
