"""A pack's ``mapping.toml`` and the ``orrery_link.map`` compiled from it (docs/pack-mapping.md).

Sources resolve against the link frames' EDS layouts, so the link app carries byte offsets
only and no mission or orrery names.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from sim.contract import CONTRACT_VERSION, MAX_RODS, MAX_THRUSTERS, MAX_WHEELS

#: Header line of a compiled table; the link app refuses any other.
MAP_HEADER = f"orrery-link-map {CONTRACT_VERSION}"

#: Byte width of each mapped scalar type.
TYPE_BYTES = {
    "u8": 1,
    "i8": 1,
    "u16": 2,
    "i16": 2,
    "u32": 4,
    "i32": 4,
    "u64": 8,
    "i64": 8,
    "f32": 4,
    "f64": 8,
}
ScalarType = Literal["u8", "i8", "u16", "i16", "u32", "i32", "u64", "i64", "f32", "f64"]

#: Slots per actuator target group; ``torque`` is the CMD body torque.
TARGET_SLOTS = {"wheel": MAX_WHEELS, "thruster": MAX_THRUSTERS, "rod": MAX_RODS, "torque": 3}

#: Containers of the contract's own topics; part topics come from ``registry/parts.toml``.
CORE_CONTAINERS = {"SENSOR": "BSK_LINK/SensorFrame"}
#: ``STEP`` is not an EDS container: its fields by name.
STEP_FIELDS = {"SimTimeS": (0, "f64"), "Frame": (8, "u64")}

MID_MAX = 0xFFFF
SOURCE = re.compile(
    r"^(?P<topic>[A-Z][A-Z0-9_]*)\.(?P<field>[A-Za-z_][A-Za-z0-9_]*)(?:\[(?P<index>\d+)\])?$"
)
TARGET = re.compile(r"^(?P<group>wheel|thruster|rod|torque)\[(?P<slot>\d+)\]$")
#: A device, input, output or model name, as the device host reads it.
DEVICE_NAME = r"^[a-z][a-z0-9_]{0,31}$"
CONFIG_KEY = r"^[A-Za-z_][A-Za-z0-9_.-]{0,46}$"
#: One field of a map line: no blank and no ``#``, which starts a comment.
MAP_TOKEN = re.compile(r"^[^\s#]{1,200}$")
#: The device host's path for the device host library, below the image's ``exe/cpu1``.
DEVICE_HOST = "orrery_devices.so"


class MappingError(ValueError):
    """A ``mapping.toml`` that does not parse, or names what the link frames lack."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Step(_Model):
    """``[step]``: the message whose arrival ends a step."""

    end: int = Field(ge=0, le=MID_MAX)


class Wakeup(_Model):
    """``[[wakeup]]``: a message the link app sends each due step, after the world's frames."""

    mid: int = Field(ge=0, le=MID_MAX)
    kind: Literal["tlm", "cmd"] = "cmd"
    code: int = Field(default=0, ge=0, le=127)
    every: int = Field(default=1, ge=1)
    offset: int = Field(default=0, ge=0)


class IngressField(_Model):
    """One value written into an ingress message."""

    source: str = Field(pattern=SOURCE.pattern)
    offset: int = Field(ge=0)
    type: ScalarType
    scale: float = 1.0
    bias: float = 0.0
    instance: int | None = Field(default=None, ge=0)


class Ingress(_Model):
    """``[[ingress]]``: a pack message built from the world's frames each step."""

    mid: int = Field(ge=0, le=MID_MAX)
    kind: Literal["tlm", "cmd"] = "tlm"
    size: int = Field(ge=1, le=65535)
    code: int = Field(default=0, ge=0, le=127)
    field: list[IngressField] = Field(min_length=1)

    @model_validator(mode="after")
    def _fields_fit(self) -> Ingress:
        for item in self.field:
            end = item.offset + TYPE_BYTES[item.type]
            if end > self.size:
                raise ValueError(
                    f"ingress {self.mid:#06x}: {item.source} at {item.offset} ({item.type}) "
                    f"ends at byte {end}, past its size {self.size}"
                )
        return self


class EgressField(_Model):
    """One value read from an egress message into a commanded slot."""

    offset: int = Field(ge=0)
    type: ScalarType
    target: str = Field(pattern=TARGET.pattern)
    scale: float = 1.0
    bias: float = 0.0


class Egress(_Model):
    """``[[egress]]``: a pack message the link app reads commands from."""

    mid: int = Field(ge=0, le=MID_MAX)
    field: list[EgressField] = Field(min_length=1)


class DeviceInput(_Model):
    """``[[device.input]]``: a world value the device's model reads each step."""

    name: str = Field(pattern=DEVICE_NAME)
    source: str = Field(pattern=SOURCE.pattern)
    scale: float = 1.0
    bias: float = 0.0
    instance: int | None = Field(default=None, ge=0)


class DeviceOutput(_Model):
    """``[[device.output]]``: a value the device's model commands, and the slot it fills."""

    name: str = Field(pattern=DEVICE_NAME)
    target: str = Field(pattern=TARGET.pattern)
    scale: float = 1.0
    bias: float = 0.0


class Device(_Model):
    """``[[device]]``: a device the pack's drivers open, answered by a model library."""

    name: str = Field(pattern=DEVICE_NAME)
    bus: Literal["serial", "i2c", "can"]
    #: Serial and I2C: the device path the driver opens. CAN: the interface name.
    path: str
    address: int | None = Field(default=None, ge=0, le=0x3FF)
    #: The model library, relative to the image's ``exe/cpu1``.
    library: str
    model: str = Field(pattern=CONFIG_KEY)
    closes_step: bool = False
    config: dict[str, str | int | float | bool] = Field(default_factory=dict)
    input: list[DeviceInput] = Field(default_factory=list)
    output: list[DeviceOutput] = Field(default_factory=list)

    @model_validator(mode="after")
    def _placed(self) -> Device:
        where = f"device {self.name}"
        if self.bus == "can":
            if not re.match(r"^[a-z][a-z0-9_-]{0,14}$", self.path):
                raise ValueError(f"{where}: a CAN path is an interface name such as can0")
        elif not (self.path.startswith("/") and MAP_TOKEN.match(self.path)):
            raise ValueError(
                f"{where}: {self.path!r} is not an absolute path without blanks or '#'"
            )
        if (self.bus == "i2c") != (self.address is not None):
            raise ValueError(f"{where}: an I2C device takes an address; no other bus does")
        library = PurePosixPath(self.library)
        if (
            not MAP_TOKEN.match(self.library)
            or library.is_absolute()
            or ".." in library.parts
            or self.library == DEVICE_HOST
        ):
            raise ValueError(f"{where}: library {self.library!r} is not a path below exe/cpu1")
        for key, value in self.config.items():
            if not re.match(CONFIG_KEY, key) or not MAP_TOKEN.match(config_text(value)):
                raise ValueError(f"{where}: config {key} = {value!r} must be one word without '#'")
        for kind, names in (
            ("input", [i.name for i in self.input]),
            ("output", [o.name for o in self.output]),
        ):
            repeated = sorted({n for n in names if names.count(n) > 1})
            if repeated:
                raise ValueError(f"{where}: {kind} {', '.join(repeated)} repeats")
        if self.closes_step and not self.output:
            raise ValueError(f"{where}: a device that closes the step has outputs to write")
        return self


def config_text(value: str | int | float | bool) -> str:
    """A config value as the model reads it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    return str(value)


class Mapping(_Model):
    """A whole ``mapping.toml``."""

    contract: int
    step: Step
    wakeup: list[Wakeup] = Field(default_factory=list)
    ingress: list[Ingress] = Field(default_factory=list)
    egress: list[Egress] = Field(default_factory=list)
    device: list[Device] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Mapping:
        if self.contract != CONTRACT_VERSION:
            raise ValueError(
                f"mapping speaks link contract {self.contract}; orrery runs {CONTRACT_VERSION}"
            )
        mids = [i.mid for i in self.ingress]
        repeated = sorted({m for m in mids if mids.count(m) > 1})
        if repeated:
            raise ValueError(f"ingress messages repeat: {', '.join(f'{m:#06x}' for m in repeated)}")
        outs = [e.mid for e in self.egress]
        repeated = sorted({m for m in outs if outs.count(m) > 1})
        if repeated:
            raise ValueError(f"egress messages repeat: {', '.join(f'{m:#06x}' for m in repeated)}")
        built = set(mids) & (set(outs) | {self.step.end})
        if built:
            raise ValueError(
                "a message the link app builds is also one it reads: "
                + ", ".join(f"{m:#06x}" for m in sorted(built))
            )
        names = [d.name for d in self.device]
        repeated = sorted({n for n in names if names.count(n) > 1})
        if repeated:
            raise ValueError(f"devices repeat: {', '.join(repeated)}")
        buses: dict[str, str] = {}
        placed: set[tuple[str, int | None]] = set()
        for device in self.device:
            if buses.setdefault(device.path, device.bus) != device.bus:
                raise ValueError(f"{device.path} is placed as two kinds of bus")
            spot = (device.path, device.address)
            if device.bus != "can" and spot in placed:
                raise ValueError(
                    f"device {device.name}: another device answers at {device.path}"
                    + (f" address {device.address:#04x}" if device.address is not None else "")
                )
            placed.add(spot)
        slots: dict[str, set[int]] = {}
        for item in self._targets():
            match = TARGET.match(item.target)
            assert match is not None
            group, slot = match["group"], int(match["slot"])
            if slot >= TARGET_SLOTS[group]:
                raise ValueError(
                    f"{item.target}: the frame carries {TARGET_SLOTS[group]} {group} slots"
                )
            if slot in slots.setdefault(group, set()):
                raise ValueError(f"{item.target} is mapped twice")
            slots[group].add(slot)
        return self

    def _targets(self) -> list[EgressField | DeviceOutput]:
        """Every value that fills a commanded slot: egress fields, then device outputs."""
        found: list[EgressField | DeviceOutput] = [f for e in self.egress for f in e.field]
        return found + [o for d in self.device for o in d.output]

    def counts(self) -> dict[str, int]:
        """Actuators per group the ACTUATORS frame carries: one past the highest slot mapped."""
        top = {"wheel": 0, "thruster": 0, "rod": 0}
        for item in self._targets():
            match = TARGET.match(item.target)
            assert match is not None
            if match["group"] in top:
                top[match["group"]] = max(top[match["group"]], int(match["slot"]) + 1)
        return top


def parse_mapping(text: str, name: str = "mapping.toml") -> Mapping:
    """Check a mapping's text; raises MappingError naming ``name`` and the problem."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise MappingError(f"{name}: {exc}") from exc
    try:
        return Mapping.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise MappingError(f"{name}: {where}: {first['msg']}") from exc


def load_mapping(path: Path) -> Mapping:
    """Read and check a ``mapping.toml``."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise MappingError(f"{path}: {exc}") from exc
    return parse_mapping(text, str(path))


@dataclass(frozen=True)
class Source:
    """A resolved source: the frame topic, byte offset and type, and an instance selector."""

    topic: str
    offset: int
    type: str
    instance_offset: int | None = None
    instance_type: str | None = None


def _scalar(cbase: str, bits: int) -> str:
    """The map type of an EDS leaf."""
    kind = {"float": "f", "uint": "u", "int": "i"}.get(cbase)
    name = f"{kind}{bits}" if kind else ""
    if name not in TYPE_BYTES:
        raise MappingError(f"an EDS {cbase} of {bits} bits has no map type")
    return name


@cache
def _layouts() -> dict[str, dict[str, tuple[int, str]]]:
    """Field name -> (byte offset, type) for the container of every frame topic."""
    from codegen.eds2cosmos import build_eds
    from codegen.eds_model import Leaf
    from codegen.eds_sources import CFS, MISSION_DEFS_EDS
    from sim.parts import load_registry

    containers = dict(CORE_CONTAINERS)
    for part in load_registry():
        containers.setdefault(part.zmq_topic, part.eds_container)
    eds = build_eds(CFS, MISSION_DEFS_EDS)
    out: dict[str, dict[str, tuple[int, str]]] = {"STEP": dict(STEP_FIELDS)}
    for topic, container in containers.items():
        _, elem, owner = eds._lookup(container)
        fields: dict[str, tuple[int, str]] = {}
        bits = 0
        for item in eds.container_items(elem, "", 0, owner):
            if isinstance(item, Leaf) and item.cbase in ("float", "uint", "int"):
                if bits % 8 == 0:
                    fields[item.name.lstrip(".")] = (bits // 8, _scalar(item.cbase, item.bits))
            bits += item.bits * item.array_count
        out[topic] = fields
    return out


def _instance_fields() -> dict[str, str]:
    """Topic -> the field that names a multi-instance frame's instance."""
    from sim.parts import load_registry

    return {part.zmq_topic: part.instance_field for part in load_registry() if part.instance_field}


def resolve(source: str, instance: int | None = None) -> Source:
    """Resolve ``TOPIC.Field[i]`` to its frame offset and type."""
    match = SOURCE.match(source)
    if match is None:
        raise MappingError(f"{source}: a source is TOPIC.Field or TOPIC.Field[i]")
    topic, name = match["topic"], match["field"]
    layouts = _layouts()
    if topic not in layouts:
        raise MappingError(f"{source}: no frame on topic {topic} ({', '.join(sorted(layouts))})")
    key = name if match["index"] is None else f"{name}_{match['index']}"
    fields = layouts[topic]
    if key not in fields:
        if match["index"] is None and f"{name}_0" in fields:
            raise MappingError(f"{source}: {name} is an array; name an element, {name}[0]")
        raise MappingError(f"{source}: {topic} has no field {key.replace('_', '[', 1)}")
    offset, kind = fields[key]
    if instance is None:
        return Source(topic, offset, kind)
    selector = _instance_fields().get(topic)
    if not selector:
        raise MappingError(f"{source}: {topic} is one frame per step, so it takes no instance")
    inst_offset, inst_type = fields[selector]
    return Source(topic, offset, kind, inst_offset, inst_type)


def _number(value: float) -> str:
    """A scale or bias as the shortest text C's strtod reads back exactly."""
    return repr(float(value))


def compile_map(mapping: Mapping) -> str:
    """Return the ``orrery_link.map`` text for a checked mapping."""
    counts = mapping.counts()
    lines = [
        MAP_HEADER,
        f"counts {counts['wheel']} {counts['thruster']} {counts['rod']}",
        f"end {mapping.step.end}",
    ]
    for wake in mapping.wakeup:
        lines.append(f"wake {wake.mid} {wake.kind} {wake.code} {wake.every} {wake.offset}")
    for index, ingress in enumerate(mapping.ingress):
        lines.append(f"msg {index} {ingress.mid} {ingress.kind} {ingress.size} {ingress.code}")
    for index, ingress in enumerate(mapping.ingress):
        for item in ingress.field:
            src = resolve(item.source, item.instance)
            line = (
                f"in {index} {src.topic} {src.offset} {src.type} {item.offset} {item.type} "
                f"{_number(item.scale)} {_number(item.bias)}"
            )
            if item.instance is not None:
                line += f" {src.instance_offset} {src.instance_type} {item.instance}"
            lines.append(line)
    for egress in mapping.egress:
        for item in egress.field:
            match = TARGET.match(item.target)
            assert match is not None
            lines.append(
                f"out {egress.mid} {item.offset} {item.type} {match['group']} {match['slot']} "
                f"{_number(item.scale)} {_number(item.bias)}"
            )
    lines += _device_lines(mapping)
    return "\n".join(lines) + "\n"


def _device_lines(mapping: Mapping) -> list[str]:
    """The ``device``, ``dcfg``, ``din`` and ``dout`` lines (docs/pack-devices.md)."""
    lines: list[str] = []
    inputs: list[str] = []
    outputs: list[str] = []
    for index, device in enumerate(mapping.device):
        lines.append(
            f"device {index} {device.name} {device.bus} {device.path} {device.address or 0} "
            f"{int(device.closes_step)} {device.library} {device.model}"
        )
        for key, value in sorted(device.config.items()):
            lines.append(f"dcfg {index} {key} {config_text(value)}")
        for item in device.input:
            src = resolve(item.source, item.instance)
            line = (
                f"din {len(inputs)} {index} {item.name} {src.topic} {src.offset} {src.type} "
                f"{_number(item.scale)} {_number(item.bias)}"
            )
            if item.instance is not None:
                line += f" {src.instance_offset} {src.instance_type} {item.instance}"
            inputs.append(line)
        for item in device.output:
            match = TARGET.match(item.target)
            assert match is not None
            outputs.append(
                f"dout {len(outputs)} {index} {item.name} {match['group']} {match['slot']} "
                f"{_number(item.scale)} {_number(item.bias)}"
            )
    return lines + inputs + outputs
