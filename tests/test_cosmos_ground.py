"""Preparing COSMOS for a scenario: reuse, replacement, stale limits and absence."""

from __future__ import annotations

import urllib.error
from pathlib import Path
from typing import Any

import pytest

from sim import cosmos_ground

REPO = Path(__file__).resolve().parents[1]
PAIR = REPO / "sim" / "scenarios" / "pair_ops.toml"


class FakeCosmos:
    """Plugins, out-of-limits items and the calls made, in place of the COSMOS API."""

    def __init__(self, plugins: list[str], out_of_limits: list[list[str]] | None = None) -> None:
        """Start with installed plugin names and out-of-limits rows."""
        self.plugins = list(plugins)
        self.lines: dict[str, list[str]] = {}
        self.out_of_limits = out_of_limits or []
        self.calls: list[tuple[str, ...]] = []
        self.open_transfers: dict[str, list[str]] = {}

    def engine(self, _token: str, method: str, path: str, body: Any = None) -> Any:  # noqa: ANN401 - JSON
        """Answer one CFDP engine request: list the open transactions or cancel one."""
        prefix, _, action = path.partition("?")[0].rpartition("/")
        if method == "GET" and action == "transactions":
            return [{"id": tid, "state": "ACTIVE"} for tid in self.open_transfers.get(prefix, [])]
        if method == "POST" and action == "cancel":
            self.calls.append(("cancel", prefix, body["transaction_id"]))
            self.open_transfers[prefix].remove(body["transaction_id"])
            return body["transaction_id"]
        raise AssertionError(f"unexpected engine request {method} {path}")

    def rpc(self, _token: str, method: str, *params: object) -> Any:  # noqa: ANN401 - JSON
        """Answer one JSON-RPC call."""
        self.calls.append((method, *map(str, params)))
        if method == "get_out_of_limits":
            return self.out_of_limits
        if method in ("get_target_names", "get_interface_names"):
            return [
                f"{kind}_{n}{suffix}"
                for kind in ("SAT", "TRUTH", "CFDP")
                for n in ("CHIEF", "DEPUTY")
                for suffix in ("", "_INT")
            ]
        return None

    def uninstall(self, _token: str, name: str) -> None:
        """Remove a plugin."""
        self.calls.append(("uninstall", name))
        self.plugins.remove(name)

    def upload(self, _token: str, gem: Path) -> dict[str, Any]:
        """Propose installing a gem."""
        return {"name": gem.name, "variables": {}, "plugin_txt_lines": []}

    def install(self, _token: str, proposal: dict[str, Any]) -> None:
        """Install a proposed gem."""
        name = f"{proposal['name']}__0"
        self.calls.append(("install", name))
        self.plugins.append(name)
        self.lines[name] = proposal["plugin_txt_lines"]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> FakeCosmos:
    """A COSMOS serving an old orrery plugin and no CFDP plugin."""
    cosmos = FakeCosmos(["openc3-cosmos-orrery-0.1.57.gem__0", "openc3-cosmos-demo-7.5.1.gem__0"])
    monkeypatch.setattr(cosmos_ground, "login", lambda: "token")
    monkeypatch.setattr(cosmos_ground, "rpc", cosmos.rpc)
    monkeypatch.setattr(cosmos_ground, "installed", lambda _t: list(cosmos.plugins))
    monkeypatch.setattr(
        cosmos_ground,
        "plugin_info",
        lambda _t, name: {"plugin_txt_lines": cosmos.lines.get(name, [])},
    )
    monkeypatch.setattr(cosmos_ground, "uninstall", cosmos.uninstall)
    monkeypatch.setattr(cosmos_ground, "upload", cosmos.upload)
    monkeypatch.setattr(cosmos_ground, "install", cosmos.install)
    monkeypatch.setattr(cosmos_ground, "_engine", cosmos.engine)
    gem = tmp_path_factory.mktemp("gems") / "openc3-cosmos-cfdp-0.1.0.gem"
    gem.write_bytes(b"gem")
    monkeypatch.setattr(cosmos_ground, "CFDP_GEM_FILE", gem)
    return cosmos


def test_a_new_scenario_replaces_the_orrery_plugin_and_installs_cfdp(
    fake: FakeCosmos, tmp_path: Path
) -> None:
    """The old orrery gem is removed, the scenario's gem and the CFDP engines installed."""
    ready = cosmos_ground.prepare(PAIR, log=lambda _l: None, work=tmp_path)
    assert ready.state == "ready" and ready.installed and ready.cfdp, ready.detail
    assert ("uninstall", "openc3-cosmos-orrery-0.1.57.gem__0") in fake.calls
    assert ready.plugin is not None and f"{ready.plugin}__0" in fake.plugins
    assert "openc3-cosmos-demo-7.5.1.gem__0" in fake.plugins
    assert ready.targets == ["SAT_CHIEF", "TRUTH_CHIEF", "SAT_DEPUTY", "TRUTH_DEPUTY"]


def test_flying_the_same_scenario_again_installs_nothing_and_clears_stale_limits(
    fake: FakeCosmos, tmp_path: Path
) -> None:
    """A served gem is reused; its targets' out-of-limits items are reset, others untouched."""
    cosmos_ground.prepare(PAIR, log=lambda _l: None, work=tmp_path)
    fake.calls.clear()
    fake.out_of_limits = [
        ["SAT_DEPUTY", "FCS_HK_TLM", "MODE", "RED"],
        ["INST", "HEALTH_STATUS", "TEMP1", "RED_HIGH"],
    ]
    ready = cosmos_ground.prepare(PAIR, log=lambda _l: None, work=tmp_path)
    assert ready.state == "ready" and not ready.installed
    assert not [c for c in fake.calls if c[0] in ("install", "uninstall")], fake.calls
    assert ready.cleared == 1
    assert ("disable_limits", "SAT_DEPUTY", "FCS_HK_TLM", "MODE") in fake.calls
    assert ("enable_limits", "SAT_DEPUTY", "FCS_HK_TLM", "MODE") in fake.calls
    assert not [c for c in fake.calls if "INST" in c]


def test_transfers_left_open_by_an_earlier_flight_are_canceled_before_boot(
    fake: FakeCosmos, tmp_path: Path
) -> None:
    """CF reuses transaction ids at every boot, so each engine's open transactions are canceled."""
    fake.open_transfers = {"/cfdp-chief": ["25__3", "23__1"], "/cfdp-deputy": []}
    ready = cosmos_ground.prepare(PAIR, log=lambda _l: None, work=tmp_path)
    assert ready.state == "ready" and ready.canceled == 2, ready
    assert ("cancel", "/cfdp-chief", "25__3") in fake.calls
    assert fake.open_transfers == {"/cfdp-chief": [], "/cfdp-deputy": []}


def test_a_cosmos_that_does_not_answer_leaves_the_run_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No COSMOS: prepare reports absent and raises nothing."""

    def refuse() -> str:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(cosmos_ground, "login", refuse)
    ready = cosmos_ground.prepare(PAIR, log=lambda _l: None)
    assert ready.state == "absent" and "does not answer" in ready.detail


def test_without_the_cfdp_gem_the_targets_still_install(
    fake: FakeCosmos, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A missing CFDP gem leaves CFDP out and says so; the flight targets install."""
    monkeypatch.setattr(cosmos_ground, "CFDP_GEM_FILE", tmp_path / "absent.gem")
    ready = cosmos_ground.prepare(PAIR, log=lambda _l: None, work=tmp_path)
    assert ready.state == "ready" and not ready.cfdp
    assert "no CFDP plugin gem" in ready.detail
    assert not [p for p in fake.plugins if p.startswith("openc3-cosmos-cfdp")]


def test_cfdp_engine_widths_are_read_from_plugin_lines() -> None:
    """Each engine's sequence_number_length options are listed under its name."""
    from codegen.emit_plugin import cfdp_plugin_lines
    from sim.fleet import scenario_vehicles

    lines = cfdp_plugin_lines(scenario_vehicles(PAIR), "/root")
    assert cosmos_ground.cfdp_engines(lines) == {
        "CFDP_CHIEF": ["1", "1"],
        "CFDP_DEPUTY": ["1", "1"],
    }
