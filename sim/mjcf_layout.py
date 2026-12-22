"""Lay out a MuJoCo model at its starting pose: every geom's place, shape and colour.

Loads the file with Basilisk's MuJoCo, so a model that loads here is one the world flies.
Writes JSON to ``--out``; a model MuJoCo refuses exits 1 with its error on stderr.

    python -m sim.mjcf_layout model.xml --out layout.json
"""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np

#: MuJoCo's ``mjtGeom`` codes, by name.
GEOM_TYPES = {
    0: "plane",
    1: "hfield",
    2: "sphere",
    3: "capsule",
    4: "ellipsoid",
    5: "cylinder",
    6: "box",
    7: "mesh",
    8: "sdf",
}
#: Geom types Basilisk sends to the renderer; the rest are flown but never drawn.
DRAWN = frozenset({"sphere", "capsule", "ellipsoid", "cylinder", "box"})


def mrp_to_dcm(sigma: np.ndarray) -> np.ndarray:
    """``[BN]`` of an MRP ``sigma_BN``: it maps inertial components to body components."""
    s2 = float(sigma @ sigma)
    tilde = np.array(
        [[0.0, -sigma[2], sigma[1]], [sigma[2], 0.0, -sigma[0]], [-sigma[1], sigma[0], 0.0]]
    )
    return np.eye(3) + (8.0 * tilde @ tilde - 4.0 * (1.0 - s2) * tilde) / (1.0 + s2) ** 2


def quat_to_dcm(q: np.ndarray) -> np.ndarray:
    """The rotation of a unit quaternion ``(w, x, y, z)``, as MuJoCo writes it."""
    w, x, y, z = q / np.linalg.norm(q)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ]
    )


def dcm_to_quat(m: np.ndarray) -> list[float]:
    """The unit quaternion ``(w, x, y, z)`` of a rotation matrix, with ``w >= 0``."""
    trace = float(np.trace(m))
    if trace > 0:
        s = 2.0 * np.sqrt(trace + 1.0)
        q = [0.25 * s, (m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s]
    else:
        i = int(np.argmax(np.diag(m)))
        j, k = (i + 1) % 3, (i + 2) % 3
        s = 2.0 * np.sqrt(1.0 + m[i, i] - m[j, j] - m[k, k])
        q = [0.0, 0.0, 0.0, 0.0]
        q[0] = (m[k, j] - m[j, k]) / s
        q[1 + i] = 0.25 * s
        q[1 + j] = (m[j, i] + m[i, j]) / s
        q[1 + k] = (m[k, i] + m[i, k]) / s
    out = np.array(q) / np.linalg.norm(q)
    return [float(v) for v in (out if out[0] >= 0 else -out)]


def _names(root: ET.Element) -> dict[str, list[str]]:
    """The named joints, sites and actuators of the model, in file order."""
    actuators = [
        str(child.get("name"))
        for block in root.iter("actuator")
        for child in block
        if child.get("name")
    ]
    joints = [
        str(e.get("name")) for e in root.iter() if e.tag in ("joint", "freejoint") and e.get("name")
    ]
    sites = [str(e.get("name")) for e in root.iter("site") if e.get("name")]
    return {"joints": joints, "sites": sites, "actuators": actuators}


def _load(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load the model, read its geoms, then step it zero time for each body's pose.

    A body's pose is ``(parent, r_BN_N, [BN])``. Geoms are copied out before the sim
    initializes: reading what ``getGeomInfos`` returned after that crashes.
    """
    from Basilisk.simulation import mujoco
    from Basilisk.utilities import SimulationBaseClass, macros

    scene = mujoco.MJScene.fromFile(str(path))
    infos = scene.getGeomInfos()
    geoms = [
        {
            "body": str(info.bodyName),
            "type": int(info.type),
            "size": [float(v) for v in list(info.size)],
            "pos": np.array(list(info.pos), dtype=float),
            "quat": np.array(list(info.quat), dtype=float),
            "rgba": [float(v) for v in list(info.rgba)],
        }
        for info in (infos[i] for i in range(len(infos)))
    ]
    sim = SimulationBaseClass.SimBaseClass()
    process = sim.CreateNewProcess("layout")
    process.addTask(sim.CreateNewTask("layout", macros.sec2nano(1.0)))
    sim.AddModelToTask("layout", scene)
    sim.InitializeSimulation()
    sim.ConfigureStopTime(0)
    sim.ExecuteSimulation()
    poses = {}
    for name in scene.getBodyNames():
        state = scene.getBody(name).getOrigin().stateOutMsg.read()
        poses[str(name)] = (
            str(scene.getBodyParentName(name)),
            np.array(state.r_BN_N, dtype=float),
            mrp_to_dcm(np.array(state.sigma_BN, dtype=float)),
        )
    return geoms, poses


def layout(path: Path) -> dict[str, Any]:
    """Return every body and geom of the model at ``path`` in the model's world frame."""
    root = ET.parse(path).getroot()
    raw, poses = _load(path)
    bodies = [
        {
            "name": name,
            "parent": parent,
            "position": [float(v) for v in r],
            "quaternion": dcm_to_quat(bn.T),
        }
        for name, (parent, r, bn) in poses.items()
    ]
    geoms = []
    for geom in raw:
        if geom["body"] not in poses:
            continue
        kind = GEOM_TYPES.get(geom["type"], f"type {geom['type']}")
        _, r_body, bn = poses[geom["body"]]
        geoms.append(
            {
                "body": geom["body"],
                "type": kind,
                "size": geom["size"],
                "position": [float(v) for v in r_body + bn.T @ geom["pos"]],
                "quaternion": dcm_to_quat(bn.T @ quat_to_dcm(geom["quat"])),
                "rgba": geom["rgba"],
                "drawn": kind in DRAWN,
            }
        )
    # Basilisk reports no geom of the world body, and draws none.
    world = [
        str(g.get("type", "sphere")) for w in root.iter("worldbody") for g in w.findall("geom")
    ]
    return {"bodies": bodies, "geoms": geoms, "world_geoms": world, **_names(root)}


def main(argv: list[str] | None = None) -> int:
    """Write the layout of one model, or report why MuJoCo refuses it."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("model", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = layout(args.model)
    except Exception as exc:
        lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
        print("; ".join(lines) or type(exc).__name__, file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
