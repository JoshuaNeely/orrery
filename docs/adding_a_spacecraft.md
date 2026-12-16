# Adding a spacecraft

A new spacecraft is one `[[spacecraft]]` block in a scenario. `sim/fleet.py`
assigns its ports from the block's position, and `scripts/fleet.sh up`
generates its container services (`codegen/compose_fleet.py`). `compose.yml`
holds the hand-written services for the stock pair, `chief` and `deputy`
(`sim/scenarios/pair_ops.toml`), and is the template the generated services
copy. You do not edit it to add a spacecraft.

This guide adds a third spacecraft, `relay`.

## 1. The scenario

Copy the deputy block in `sim/scenarios/pair_ops.toml` and rename it. The
block's **position** sets its ports and its **name** sets its ground identity;
you never write ports:

```toml
[[spacecraft]]
name = "relay"          # -> COSMOS targets SAT_RELAY and TRUTH_RELAY
# ... copy the deputy block's [spacecraft.*] sections
```

Ports for block N (`sim/fleet.py`): telemetry `5050+2N`, uplink `5051+2N`,
truth TCP `5150+2N`, sensor `5580+20N`, command `5581+20N`, truth ZMQ
`5590+20N`. The third block (N=2) gets telemetry `5054`, uplink `5055`, truth
TCP `5154`, sensor `5620` and command `5621`.

## 2. Generated services

For each name `compose.yml` does not define, `up` writes an overlay under
`state/compose/` with two services, `orrery-<name>` and
`orrery-truth-<name>`, and prints what it added. They copy chief's services,
changing the name, container name, `ORRERY_VEHICLE`, the `<NAME>_*` port
variables, the truth gateway's `--instance`, and the mounted firmware build
(`cfs_mission/mission/build-<name>`). The overlay is regenerated on every `up`;
do not edit it.

Names that collide with orrery services (`world`, `sync`, `mission`, `camera`,
anything starting with `truth`, and others in `codegen/compose_fleet.py`) or
with a stock spacecraft's port variables (`deputy-x` would read `DEPUTY_X_*`)
are rejected before launch.

## 3. Fly it

```bash
scripts/fleet.sh up sim/scenarios/pair_ops.toml    # or your scenario file
scripts/fleet.sh status sim/scenarios/pair_ops.toml
scripts/fleet.sh down
```

`tests/test_compose_fleet.py` covers the generated services and
`tests/test_compose_contract.py` covers `compose.yml`; `uv run pytest` reports
a broken rule before anything launches.
