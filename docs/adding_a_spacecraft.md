# Adding a spacecraft

A new spacecraft is one `[[spacecraft]]` block in a scenario. `sim/fleet.py`
assigns its flight slot and ports from the block's position, and the control
service boots it in that slot on a flight computer. Nothing in `compose.yml`
names a spacecraft, so adding one is a scenario edit only.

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

Ports for block N (`sim/fleet.py`): telemetry `5050+2N`, uplink `5051+2N`
(from block 5 on, two higher: `5060` and `5061` belong to block 0's CFDP link),
CFDP `5300+N` (block 0: `5060`) on the link service and `5500+N` on the flight
computer, truth TCP `5150+2N`, sensor `5580+20N`, command `5581+20N`, truth ZMQ
`5590+20N`. The third block (N=2) gets telemetry `5054`, uplink `5055`, truth
TCP `5154`, sensor `5620` and command `5621`.

## 2. Flight slots

Block N flies in slot N. `compose.yml` declares the flight computers: `fsw-<i>`
hosts slots `i*K … i*K+K-1` (`ORRERY_FSW_SLOTS=K`) and publishes their ground
ports. `python -m control status` shows how many slots the services offer; a
scenario with more spacecraft than slots is refused before anything builds.
To fly more, raise `ORRERY_FSW_SLOTS` or add an `fsw-<i>` service, publish its
slots' ground ports, list it in `control`'s `ORRERY_FSW_URLS`, and publish the
world's truth ports for the new slots.

Spacecraft names must be lowercase letters, digits, `_` or `-`, starting with a
letter or digit; the console and `control` reject others before launch.

## 3. Fly it

```bash
uv run python -m control plan sim/scenarios/pair_ops.toml   # or your scenario file
uv run python -m control run sim/scenarios/pair_ops.toml
uv run python -m control status
```

`tests/test_control_plan.py` covers slots and ports, and
`tests/test_compose_contract.py` covers `compose.yml`; `uv run pytest` reports
a broken rule before anything launches.
