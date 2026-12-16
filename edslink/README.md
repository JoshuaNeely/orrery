# edslink: the mission EDS compiled to a runtime database

NASA's EdsLib toolchain (`cfs_mission/cFS/tools/eds`) compiles the mission's EDS
XML into a runtime database and a CPython binding, so the simulator encodes and
decodes exactly the packets the flight software and COSMOS use.

| Artifact | What it is |
| --- | --- |
| `dist/orrery_eds_db.so` | every package this mission is built from: cFE modules, cFS apps, cFS message headers, mission defines, and the `BSK_LINK` link containers |
| `dist/EdsLib.so` | CPython binding: `import EdsLib; EdsLib.Database("orrery")` |

## Build

```bash
uv run python -m codegen.eds_sources --write   # only when the EDS file list changes
./edslink/build.sh                             # check -> prep -> build -> install
```

Needs `cmake`, a C compiler, `make`, and Lua >= 5.3 headers (`apt install
liblua5.4-dev`; the cFS build image has them). Python headers come from the
project venv; `EDSLINK_PYTHON=/path/to/python` overrides the interpreter.

`build.sh` finishes by running `verify.py`, which asserts each link frame encodes to
exactly `struct.pack` bytes. `tests/test_eds_link.py` runs the same check.

## Using it from Python

Use the wrapper in `sim/eds_link.py`, which locates the database and returns bytes
ready for ZMQ:

```python
from sim.eds_link import decode_torque_command, encode_sensor_frame

sock.send_multipart([b"SENSOR", bytes(encode_sensor_frame(12.5, (-0.01, 0.0, 0.02), 401))])
command = decode_torque_command(body)  # -> TorqueCommand(sim_time_s, torque_sum_b, frame)
```

The raw binding, for containers the wrapper does not cover:

```python
import EdsLib

db = EdsLib.Database("orrery")
frame = db.Entry("BSK_LINK/SensorFrame")()
frame["SimTimeS"] = 12.5
frame["OmegaBnB"][0] = -0.01
frame["Frame"] = 401
sock.send_multipart([b"SENSOR", bytes(EdsLib.PackedObject(frame))])  # -> cFS

received = db.Entry("BSK_LINK/TorqueCommand")(EdsLib.PackedObject(body))
torque = [received["TorqueSumB"][i]() for i in range(3)]
```

`EdsLib.Database()` takes a bare name and `dlopen()`s `<name>_eds_db.so`. The binding
is linked with a `$ORIGIN` RUNPATH, so keeping both files together in `dist/` is
enough; `LD_LIBRARY_PATH` is not needed.

Calling a leaf returns a callable: `frame["Frame"]()` is an `int`, not the object.
`db.IsContainer` and `db.keys()` are unreliable; use `db.Entry("PKG/Container")`.

## Frames on the link

| Container | Size | Direction | Notes |
| --- | --- | --- | --- |
| `BSK_LINK/SensorFrame` | 40 B | Basilisk -> cFS | sim time, body rate (rad/s), frame counter — onboard knowledge only |
| `BSK_LINK/TorqueCommand` | 40 B | cFS -> Basilisk | sim time, body torque (N m), frame counter |
| `BSK_LINK/TruthState` | 112 B | Basilisk -> ground | ideal nav state; never routed through cFS (`TRUTH_<NAME>`) |

NASA's reference harness for this pattern, including topic-to-MsgId lookup and
header stamping through `CFE_MissionLib`, is
`cfs_mission/cFS/tools/eds/cfecfs/testrunner/src/core/controller_sync.py`.

## Why the link types are little-endian

`cfs_mission/mission/orrery_defs/eds/bsk_link.xml` sets `byteOrder="littleEndian"`
on every type. The non-EDS cFE runtime sends CCSDS headers big-endian and payload
items in native (x86 little-endian) order, and EdsLib follows the XML. Declaring
little-endian keeps

    EdsLib encode == C struct bytes == the LITTLE_ENDIAN items eds2cosmos emits

for link frames; the upstream `bigEndian` default would byte-swap every
multi-byte payload item.

## What this database is *not*

The ground decodes core-service telemetry with `codegen/eds2cosmos` output, which
handles the runtime's mixed byte order (big-endian headers, little-endian payloads)
that no single `DATA_BYTE_ORDER` expresses. Table-driven telemetry such as `HK`'s
combined packets has no static EDS layout; the generator flattens it to a block.
