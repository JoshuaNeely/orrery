# demo-sat

A whole mission pack: stock cFS with `ci_lab`, `to_lab` and `sch_lab`, a
driver app (`fsw/apps/demo_io`) on simulated hardware, a three-wheel rate
damper (`fsw/apps/demo_acs`), orrery's link app, time module and device host, a
C++ Basilisk extension (`world/`) and a COSMOS target (`ground/cosmos/DEMO_SAT`).
See [mission packs](../../../docs/mission-packs.md).

Each step `demo_io` reads a rate gyro at `/dev/i2c-1` address 0x68, the wheel
speeds its three wheel controllers report on `can0`, and the attitude lines of
a star tracker on `/dev/ttyS1`, then hands `demo_acs` its sensor packet; it
sends `demo_acs`'s torques to the wheel controllers, whose models
(`fsw/devices/demo_devices.c`) close the step
([pack devices](../../../docs/pack-devices.md)).

```sh
world/build.sh     # the extension wheel, in the firmware image
./build.sh         # the flight image, then pin and zip: build/demo-sat.zip
python -m control packs install build/demo-sat.zip
```

A scenario flies it with `[pack] chief = "demo-sat@1.2.0"` and places the
extension's residual torque with

```toml
[[spacecraft.modules]]
module = "demo_ext.residualTorque.ResidualTorque"
name = "residual"
settings = { torque_B = [0.0, 0.0, 0.05] }
```
