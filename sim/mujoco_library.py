"""How a scenario names a model from the MuJoCo model library: ``model = "<name>.xml"``.

A run copies each named model beside its scenario, so bskforge's relative path finds it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: A ``[[mujoco]] model`` a run flies: a library name, given as its file name.
MODEL = re.compile(r"^(?P<name>[a-z][a-z0-9_-]{0,47})\.xml$")


@dataclass(frozen=True)
class SceneModel:
    """One ``[[mujoco]]`` scene's model, and its library name when it gives one."""

    index: int
    scene: str
    model: object
    name: str | None

    def problem(self) -> str | None:
        """Why a run cannot take this model from the library, or None."""
        if self.name is not None:
            return None
        return (
            f"[[mujoco]] {self.scene!r} flies model {self.model!r}; a run takes its model "
            'from the MuJoCo model library, named as "<name>.xml"'
        )


def scene_models(doc: Mapping[str, Any]) -> list[SceneModel]:
    """Every ``[[mujoco]]`` scene's model, in file order."""
    found = []
    for index, scene in enumerate(doc.get("mujoco", [])):
        if not isinstance(scene, Mapping):
            continue
        model = scene.get("model")
        match = MODEL.match(model) if isinstance(model, str) else None
        found.append(
            SceneModel(index, str(scene.get("name")), model, match["name"] if match else None)
        )
    return found
