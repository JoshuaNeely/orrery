"""Camera frame indexes: scryer's dump names and the onboard store's."""

from pathlib import Path

from control.frames import dump_frames, resolve_frame, store_frames
from services.render import FRAME


def test_dump_frames_carry_the_sim_time_in_their_names(tmp_path: Path) -> None:
    """``<n>-t<s>-cam<id>.png`` gives the frame its sim time; a name without one gives None."""
    for name in ("000-t12.500-cam1.png", "001-t0.000-cam-1.png", "002-cam1.png", "notes.txt"):
        (tmp_path / name).write_bytes(b"")
    cameras = dump_frames(tmp_path)
    assert sorted(cameras) == ["-1", "1"], cameras
    assert [(f.name, f.sim_time) for f in cameras["1"]] == [
        ("000-t12.500-cam1.png", 12.5),
        ("002-cam1.png", None),
    ]
    assert cameras["-1"][0].sim_time == 0.0
    assert resolve_frame(tmp_path, "000-t12.500-cam1.png") == tmp_path / "000-t12.500-cam1.png"
    assert FRAME.match("000-t12.500-cam1.png") and FRAME.match("002-cam1.png")
    assert not FRAME.match("000-t-cam1.png")


def test_store_frames_take_the_sim_time_from_the_file_name(tmp_path: Path) -> None:
    """An onboard store's ``<seconds>.png`` is the frame's sim time."""
    store = tmp_path / "cam_store_1_abc"
    store.mkdir()
    (store / "30.5.png").write_bytes(b"")
    frames = store_frames(tmp_path)["1"]
    assert [(f.name, f.sim_time) for f in frames] == [("cam_store_1_abc/30.5.png", 30.5)]


def test_a_store_suffix_with_an_underscore_keeps_the_camera_id(tmp_path: Path) -> None:
    """``cam_store_1_8_ab12cd`` is camera 1: the random suffix may hold underscores."""
    store = tmp_path / "cam_store_1_8_ab12cd"
    store.mkdir()
    (store / "5.0.png").write_bytes(b"")
    assert list(store_frames(tmp_path)) == ["1"]
    assert resolve_frame(tmp_path, "cam_store_1_8_ab12cd/5.0.png") == store / "5.0.png"
