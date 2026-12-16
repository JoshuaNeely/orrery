"""Static checks on scripts/cosmos_stack.sh's plugin load path.

The script unloads the entry the registry lists and confirms the plugin serves targets.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STACK = REPO / "scripts" / "cosmos_stack.sh"


def test_the_load_never_unloads_the_name_of_what_is_not_loaded() -> None:
    """The script unloads the entry `cli list` reports, not the version being installed."""
    text = STACK.read_text(encoding="utf-8")
    assert re.search(r"run_cli list DEFAULT.*openc3-cosmos-orrery-", text, re.S), (
        "cosmos_stack.sh no longer asks the registry which entry is loaded"
    )
    assert 'unload "openc3-cosmos-orrery-$GEM_VERSION.gem__0"' not in text, (
        "unloading the version-about-to-be-installed is the race, back verbatim"
    )


def test_a_loaded_plugin_must_be_SERVING_before_the_script_says_loaded() -> None:
    """After loading, the script requires get_target_names to include SAT_CHIEF."""
    text = STACK.read_text(encoding="utf-8")
    assert "get_target_names" in text, "the registry tripwire left with the last fix"
    assert "SAT_CHIEF" in text
    tail = text[text.rindex("COSMOS stack up") :]
    assert "SERVING" in tail, "the closing sentence says loaded without saying served"


def test_the_crash_and_the_bad_value_still_refuse() -> None:
    """The script checks for a crash backtrace and a stale registry message."""
    text = STACK.read_text(encoding="utf-8")
    assert "in '<main>'" in text, "the crash signature check is gone"
    assert "No version change detected" in text, "the lying-registry check is gone"
