"""Camera wiring: the optical-navigation chain, camera commands and the image store."""

from __future__ import annotations

import math
import struct
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from Basilisk.architecture import messaging
from Basilisk.fswAlgorithms import horizonOpNav, limbFinding
from Basilisk.simulation import simpleNav
from Basilisk.utilities import macros
from bskforge.build.context import DYN_PROCESS

from sim.eds_link import CamConfig, encode_container
from sim.forge_scenario.common import ForgeError, VehicleBase

# The celestial id this Basilisk's message stream assigns Earth (CAM).
OPNAV_PLANET_TARGET = 2
# horizonOpNav pixel-noise scale; its default 0 gives every limb point infinite weight, so
# the covariance inverse fails on every fit.
OPNAV_NOISE_SF = 1.0


class CameraMixin(VehicleBase):
    """The ``ForgeBody`` part that owns its cameras.

    Each entry of ``_cameras`` is ``(camera_id, camera module, horizon module, attitude
    message, knowledge recorder, image recorder, store)``.
    """

    _cameras: list[Any]
    _captures: dict[int, list[float]]
    _limb: dict[int, tuple[tuple[float, ...], int, int, int]]
    _cam_stats: dict[str, int]
    _store_emit: Callable[[bytes], None] | None

    def _wire_cameras(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        cams: list[Any],
    ) -> None:
        """Mount an optical-navigation chain and image store on each declared camera."""
        # Optical-navigation chains (limbFinding -> horizonOpNav), one per camera in
        # ascending camera id, which is the CAMSTATE publish order.
        self._cameras: list[Any] = []
        # Capture times and newest limb record per camera; recorders are cleared on each publish.
        self._captures: dict[int, list[float]] = {}
        self._limb: dict[int, tuple[tuple[float, ...], int, int, int]] = {}
        self._cam_stats = {
            "applied": 0,
            "refused_id": 0,
            "refused_rate": 0,
            "refused_snap": 0,
            "refused_power": 0,
            "pulses": 0,
        }
        # Image-store sender, attached by the lockstep loop.
        self._store_emit: Callable[[bytes], None] | None = None
        # Shutter each camera holds while powered: its build state, then the last CAM config.
        self._cam_shutter: dict[int, int] = {}
        if cams:
            self._cameras = self._build_cameras(ctx, cams)
            self._cam_shutter = {c[0]: int(c[1].cameraIsOn) for c in self._cameras}

    def _attitude_source(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        suffix: str,
    ) -> tuple[Any, Any, str]:
        """Return (attitude message, created SimpleNav or None, label) for the camera estimator.

        Uses a declared ``estimator`` if present, otherwise a ``SimpleNav`` on truth state.
        """
        est = self.bundle.fsw.get("estimator")
        if est is not None:
            nav_msg = getattr(est, "navStateOutMsg", None) or getattr(est, "attOutMsg", None)
            if nav_msg is None:
                raise ForgeError(
                    f"{self.name}: the declared estimator {est.ModelTag!r} publishes "
                    "no attitude message a horizon can read"
                )
            return nav_msg, None, str(est.ModelTag)
        truth = simpleNav.SimpleNav()
        truth.ModelTag = f"{self.name}_opnavTruth{suffix}"
        truth.scStateInMsg.subscribeTo(self.bundle.sc.scStateOutMsg)
        ctx.register_tag(truth.ModelTag, truth)
        return truth.attOutMsg, truth, "sim truth"

    def _build_cameras(
        self,
        ctx: Any,  # noqa: ANN401 - bskforge SimContext (SWIG types inside)
        cams: list[Any],
    ) -> list[Any]:
        """Wire limbFinding -> horizonOpNav onto each camera, on a task at its render rate.

        Returns one ``(camera_id, camera module, horizon module, attitude message, knowledge
        recorder, image recorder, store)`` tuple per camera in ascending ``camera_id``;
        ``store`` is None for a nav-only camera. Only cameras after the first get a
        numeric suffix on their model tags, which keeps trajectory digests stable.

        Raises:
            ForgeError: bskforge built no module for a ``[[camera]]`` on this vehicle.
        """
        cameras: list[Any] = []
        for index, cam in enumerate(sorted(cams, key=lambda c: int(c.camera_id))):
            suffix = "" if index == 0 else str(int(cam.camera_id))
            cam_module = ctx.modules_by_tag.get(f"{cam.parent}_camera{cam.camera_id}")
            if cam_module is None:
                raise ForgeError(
                    f"{self.name}: the forge built no camera module "
                    f"'{cam.parent}_camera{cam.camera_id}' for this body"
                )
            limb = limbFinding.LimbFinding()
            limb.ModelTag = f"{self.name}_limbFinder{suffix}"
            horizon = horizonOpNav.horizonOpNav()
            horizon.ModelTag = f"{self.name}_horizonNav{suffix}"
            att_msg, truth, att_from = self._attitude_source(ctx, suffix)
            limb.imageInMsg.subscribeTo(cam_module.imageOutMsg)
            horizon.limbInMsg.subscribeTo(limb.opnavLimbOutMsg)
            horizon.cameraConfigInMsg.subscribeTo(cam_module.cameraConfigOutMsg)
            horizon.attInMsg.subscribeTo(att_msg)
            horizon.planetTarget = OPNAV_PLANET_TARGET
            horizon.noiseSF = OPNAV_NOISE_SF
            task = f"{self.name}OpNavTask{suffix}"
            process = ctx.ensure_process(DYN_PROCESS, priority=3)
            process.addTask(ctx.sim.CreateNewTask(task, macros.sec2nano(cam.render_rate)))
            if truth is not None:
                ctx.sim.AddModelToTask(task, truth)
            ctx.sim.AddModelToTask(task, limb)
            ctx.sim.AddModelToTask(task, horizon)
            print(f"{self.name}: camera{cam.camera_id} estimates against {att_from}")
            # OpNavMsg_C has no addSubscriber, so read through a recorder placed after horizon.
            recorder = horizon.opNavOutMsg.recorder()
            ctx.sim.AddModelToTask(task, recorder)
            # Images completing within one task tick share a record, so Captured is a lower bound.
            image_recorder = cam_module.imageOutMsg.recorder()
            ctx.sim.AddModelToTask(task, image_recorder)
            # Image store: Basilisk's camera saveImages writes each capture as a PNG named
            # by capture time; a nav-only camera (record_rate = 0) writes none.
            store: dict[str, Any] | None = None
            record_rate = int(getattr(cam, "record_rate", 0))
            record_mode = str(getattr(cam, "record_mode", "cadence"))
            if record_rate > 0 or record_mode == "snap":
                store_dir = Path(tempfile.mkdtemp(prefix=f"cam_store_{cam.camera_id}_"))
                cam_module.saveImages = 1
                cam_module.saveDir = f"{store_dir}/"
                store = {
                    "mode": record_mode,
                    "rate": record_rate,
                    "dir": store_dir,
                    "sent": set(),
                    "count": 0,
                    # Captures already handled, and those whose PNG was not yet on disk.
                    "pumped": 0,
                    "pending": [],
                    # Pending snapshot triggers, delivered count, and shutter state to
                    # restore once the queue drains.
                    "snap": [],
                    "snaps": 0,
                    "steady_shutter": 1,
                }
                outlet = (
                    f"every {record_rate}th capture"
                    if record_mode == "cadence"
                    else "pulse deliveries only"
                )
                print(
                    f"{self.name}: camera{cam.camera_id} store outlet ON ({outlet} -> {store_dir})"
                )
            cameras.append(
                (
                    int(cam.camera_id),
                    cam_module,
                    horizon,
                    att_msg,
                    recorder,
                    image_recorder,
                    store,
                )
            )
        return cameras

    @property
    def has_sim_opnav(self) -> bool:
        """Whether this vehicle has rendered cameras that feed OPNAV."""
        return bool(self._cameras)

    def opnav_state_bytes(self, sim_time_s: float, frame: int) -> bytes:
        """Pack one ``OpNavState`` from the lowest-numbered camera's horizon estimate."""
        assert self._cameras, "opnav_state_bytes without a rendered camera"
        camera_id, _, _, _, recorder, _, _ = self._cameras[0]
        if recorder.size():
            # Keep the newest entry and clear: a field read converts every recorded entry.
            self._limb[camera_id] = (
                tuple(float(v) for v in recorder.r_BN_B[-1]),
                int(recorder.planetID[-1]),
                int(bool(recorder.valid[-1])),
                int(bool(recorder.faultDetected[-1])),
            )
            recorder.clear()
        newest = self._limb.get(camera_id)
        if newest is None:
            # No estimate yet: report an invalid frame.
            newest = ((0.0, 0.0, 0.0), OPNAV_PLANET_TARGET, 0, 0)
        los, planet_id, valid, faulted = newest
        return encode_container(
            "BSK_LINK/OpNavState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "RBnB": los,
                "PlanetId": planet_id,
                "CameraId": int(camera_id),
                "Valid": valid,
                "FaultDetected": faulted,
            },
        )

    @property
    def has_sim_cam(self) -> bool:
        """Whether this vehicle has a commandable camera, which feeds CAMSTATE."""
        return bool(self._cameras)

    def cam_state_bytes(self, sim_time_s: float, frame: int) -> list[bytes]:
        """Pack one ``CamState`` per camera, in ascending camera id, from live module fields.

        ``Captured`` counts distinct image timeTags per estimator tick, so it is a lower bound.
        """
        assert self._cameras, "cam_state_bytes without a rendered camera"
        return [
            self._cam_state_bytes_one(camera, sim_time_s, frame)
            for camera in sorted(self._cameras, key=lambda e: e[0])
        ]

    def _drain_captures(
        self,
        camera_id: int,
        image_recorder: Any,  # noqa: ANN401 - swig recorder
    ) -> list[float]:
        """Append new capture times to this camera's list, clear the recorder, return the list."""
        log = self._captures.setdefault(camera_id, [])
        last = log[-1] if log else None
        for tag in image_recorder.timeTag:
            if tag <= 0:
                continue
            capture_s = tag / 1e9
            if capture_s != last:
                log.append(capture_s)
                last = capture_s
        image_recorder.clear()
        return log

    def _cam_state_bytes_one(
        self,
        camera: Any,  # noqa: ANN401 - camera tuple
        sim_time_s: float,
        frame: int,
    ) -> bytes:
        """Pack one camera's ``CamState``."""
        camera_id, module, _, _, _, image_recorder, _ = camera
        captures = self._drain_captures(camera_id, image_recorder)
        captured = len(captures)
        # Send stored PNGs before packing, so FramesRecorded includes this tick's sends.
        frames_recorded = self._pump_store(camera, captures)
        # Serve pending snapshot triggers from the same captures, counted in this frame.
        snapshots = self._pump_snap(camera, captures, sim_time_s)
        return encode_container(
            "BSK_LINK/CamState",
            {
                "SimTimeS": float(sim_time_s),
                "Frame": int(frame),
                "CameraId": int(camera_id),
                "Shutter": int(module.cameraIsOn),
                "RenderRateS": float(module.renderRate) / 1e9,
                "Captured": captured,
                "FramesRecorded": frames_recorded,
                "Snapshots": snapshots,
            },
        )

    def apply_cam_config(self, cfg: CamConfig) -> None:
        """Apply a camera config command; refusals are counted, not acknowledged.

        Refuses an unknown camera id and a render rate that is not positive (zero divides
        by zero in vizInterface).
        """
        assert self._cameras, "apply_cam_config without a rendered camera"
        cameras = {camera[0]: camera for camera in self._cameras}
        if cfg.camera_id not in cameras:
            self._cam_stats["refused_id"] += 1
            installed = ",".join(str(cam_id) for cam_id in sorted(cameras))
            print(
                f"[{self.name}] cam config refused: camera {cfg.camera_id} "
                f"not installed (vehicle has {installed})"
            )
            return
        camera_id, module, _, _, _, image_recorder, store = cameras[cfg.camera_id]
        if not self.powered("camera"):
            self._cam_stats["refused_power"] += 1
            print(f"[{self.name}] cam{camera_id} config refused: the camera switch is open")
            return
        if not math.isfinite(cfg.render_rate_s) or cfg.render_rate_s <= 0.0:
            self._cam_stats["refused_rate"] += 1
            print(f"[{self.name}] cam refused: rate {cfg.render_rate_s} must be > 0 (B1)")
            return
        module.cameraIsOn = 1 if cfg.shutter else 0
        self._cam_shutter[camera_id] = int(module.cameraIsOn)
        module.renderRate = round(cfg.render_rate_s * 1e9)
        self._cam_stats["applied"] += 1
        print(
            f"[{self.name}] cam{camera_id}: shutter={'OPEN' if cfg.shutter else 'CLOSED'} "
            f"rate={cfg.render_rate_s:g}s (t={cfg.sim_time_s:.1f}s frame={cfg.frame})"
        )
        if store is not None:
            # Shutter state to restore after pending snapshots; every config carries it.
            store["steady_shutter"] = 1 if cfg.shutter else 0
        if cfg.pulse:
            self._arm_snap(camera_id, module, image_recorder, store)

    def _arm_snap(
        self,
        camera_id: int,
        module: Any,  # noqa: ANN401 - swig module handle
        image_recorder: Any,  # noqa: ANN401 - swig recorder
        store: dict | None,
    ) -> None:
        """Queue a snapshot trigger and open the shutter until the next capture is sent.

        Refused and counted when the camera has no image store.
        """
        if store is None or self._store_emit is None:
            self._cam_stats["refused_snap"] += 1
            print(
                f"[{self.name}] cam{camera_id}: snap refused: no store outlet "
                "on this camera (record_rate = 0)"
            )
            return
        baseline = len(self._drain_captures(camera_id, image_recorder))
        # Allow six render periods, at least eight seconds, for the capture to render.
        deadline = self.sim_time_s + max(6.0 * module.renderRate * 1e-9, 8.0)
        store["snap"].append({"baseline": baseline, "deadline_s": deadline})
        module.cameraIsOn = 1
        self._cam_stats["pulses"] += 1
        print(
            f"[{self.name}] cam{camera_id}: capture trigger armed (baseline={baseline}, "
            f"restore={'OPEN' if store['steady_shutter'] else 'CLOSED'}, due by t={deadline:.1f}s)"
        )

    # -- image store ------------------------------------------------------------
    #
    # Topic "IMG" on the sensor PUB, outside the EDS model: packed header plus a
    # chunk. Fire-and-forget, so a slow consumer never stalls a tick; a PNG not yet
    # on disk is retried next tick.

    IMG_TOPIC = b"IMG"
    IMG_HEADER = "<QQII"  # cam id, capture ordinal, part index, part total
    IMG_CHUNK_BYTES = 16384

    def attach_store_emitter(self, emit: Callable[[bytes], None]) -> None:
        """Set the function that sends one IMG payload."""
        self._store_emit = emit

    @property
    def store_active(self) -> bool:
        """True when any camera on this body has an image store (cadence or snapshot mode)."""
        return any(camera[6] is not None for camera in self._cameras)

    def _send_capture(
        self, camera_id: int, ordinal: int, t: float, store: dict, *, note: str = ""
    ) -> str:
        """Send one capture's PNG in chunks and return its status.

        ``sent``      sent by this call;
        ``standing``  already sent earlier;
        ``absent``    not on disk (or empty) yet; retry next tick.
        """
        name = f"{t:.6f}.png"  # camera.cpp: std::to_string(sim_s), 6 decimals
        if name in store["sent"]:
            return "standing"
        path = store["dir"] / name
        if not path.is_file():
            return "absent"
        data = path.read_bytes()
        if len(data) == 0:
            return "absent"
        parts = [
            data[i : i + self.IMG_CHUNK_BYTES] for i in range(0, len(data), self.IMG_CHUNK_BYTES)
        ]
        total = len(parts)
        for index, part in enumerate(parts):
            header = struct.pack(self.IMG_HEADER, camera_id, ordinal, index, total)
            emit = self._store_emit
            if emit is not None:
                emit(header + part)
        store["sent"].add(name)
        store["count"] += 1
        # The log names the source file so tests can match a stored image to its render.
        tally = f"{total} part(s), {len(data)} B"
        print(f"[{self.name}] store: capture {ordinal} [{name}] -> {tally}{note}")
        return "sent"

    def _pump_store(self, camera: Any, capture_times: list[float]) -> int:  # noqa: ANN401 - camera tuple
        """Send every ``record_rate``-th capture's PNG and return this camera's FramesRecorded.

        Snapshot-only stores send nothing here; their rate is 0.
        """
        camera_id, _, _, _, _, _, store = camera
        if store is None or self._store_emit is None:
            return 0
        if store["mode"] == "snap":
            return int(store["count"])
        rate = store["rate"]
        # Retry pending captures before newer ones, so sends stay in ordinal order.
        pending: list[tuple[int, float]] = store.setdefault("pending", [])
        for ordinal, t in list(pending):
            if self._send_capture(camera_id, ordinal, t, store) != "absent":
                pending.remove((ordinal, t))
        for ordinal in range(int(store.get("pumped", 0)) + 1, len(capture_times) + 1):
            if ordinal % rate:
                continue
            t = capture_times[ordinal - 1]
            if self._send_capture(camera_id, ordinal, t, store) == "absent":
                pending.append((ordinal, t))
        store["pumped"] = len(capture_times)
        return int(store["count"])

    def _pump_snap(
        self,
        camera: Any,  # noqa: ANN401 - camera tuple
        capture_times: list[float],
        sim_time_s: float,
    ) -> int:
        """Serve pending snapshot triggers with the first capture after each; return the total.

        A trigger past its deadline is dropped uncounted, so CamState.Snapshots falls
        below CAM_HK.SnapshotCmds.
        """
        camera_id, module, _, _, _, _, store = camera
        if store is None or self._store_emit is None:
            return 0
        queue = store["snap"]
        for ask in list(queue):
            if sim_time_s >= ask["deadline_s"]:
                queue.remove(ask)
                print(
                    f"[{self.name}] cam{camera_id}: snap deadline passed - pulse dropped, uncounted"
                )
                continue
            delivered = False
            first = ask["baseline"] + 1
            if first <= len(capture_times):
                # Only the first capture after the trigger satisfies it, even if the cadence
                # already sent it.
                status = self._send_capture(
                    camera_id, first, capture_times[first - 1], store, note=" (capture trigger)"
                )
                delivered = status != "absent"
            if delivered:
                queue.remove(ask)
                store["snaps"] += 1
        # Shutter stays open while triggers are pending, then returns to the commanded state.
        shutter = 1 if queue else store["steady_shutter"]
        module.cameraIsOn = shutter if self.powered("camera") else 0
        return int(store["snaps"])

    def powered_shutter(self, camera: Any) -> int:  # noqa: ANN401 - camera tuple
        """The shutter a powered camera takes: open for pending snapshots, else as commanded."""
        camera_id, _, _, _, _, _, store = camera
        if store is not None:
            return 1 if store["snap"] else int(store["steady_shutter"])
        return self._cam_shutter.get(camera_id, 1)

    def _feed_camera_attitude(self) -> None:
        """Feed each camera's horizonOpNav its attitude input once per tick."""
        state = self._state_sub()
        payload = messaging.NavAttMsgPayload()
        payload.timeTag = self.sim_time_s
        payload.sigma_BN = np.asarray(state.sigma_BN, dtype=float).reshape(-1).tolist()
        payload.omega_BN_B = np.asarray(state.omega_BN_B, dtype=float).reshape(-1).tolist()
        for camera in self._cameras:
            camera[3].write(payload)
