import json

import numpy as np
import pytest
from test_remeasure import saved

from rowvision import skeleton as sk
from rowvision.framing import without_cut_off
from rowvision.pipeline import Request, analyse
from rowvision.remeasure import remeasure

SIZE = (400, 300)


def standing() -> tuple[np.ndarray, np.ndarray]:
    """Two frames of a rower well inside the picture, with a 100 pixel trunk."""
    points = np.full((2, sk.JOINT_COUNT, 2), 150.0)
    points[:, [sk.LEFT_SHOULDER, sk.RIGHT_SHOULDER], 1] = 80
    points[:, [sk.LEFT_HIP, sk.RIGHT_HIP], 1] = 180
    return points, np.full((2, sk.JOINT_COUNT), 0.9)


def test_a_rower_inside_the_picture_is_untouched() -> None:
    points, scores = standing()
    kept, sure = without_cut_off(points, scores, SIZE)
    assert np.array_equal(kept, points) and np.array_equal(sure, scores)


@pytest.mark.parametrize("place", [(395.0, 150.0), (4.0, 150.0), (150.0, 296.0), (410.0, 150.0)])
def test_a_limb_at_any_edge_goes_and_the_rest_stays(place: tuple[float, float]) -> None:
    points, scores = standing()
    points[1, sk.RIGHT_KNEE] = place
    kept, sure = without_cut_off(points, scores, SIZE)
    assert np.isnan(kept[1, sk.RIGHT_KNEE]).all() and sure[1, sk.RIGHT_KNEE] == 0
    assert np.isfinite(np.delete(kept[1], sk.RIGHT_KNEE, axis=0)).all()
    assert np.isfinite(kept[0]).all()


def test_a_hip_at_the_edge_takes_the_whole_pose() -> None:
    points, scores = standing()
    points[1, sk.LEFT_HIP, 0] = 395
    kept, sure = without_cut_off(points, scores, SIZE)
    assert np.isnan(kept[1]).all() and not sure[1].any()
    assert np.isfinite(kept[0]).all()


def test_a_head_at_the_edge_does_no_harm() -> None:
    points, scores = standing()
    points[:, sk.NOSE, 1] = 1
    assert np.isfinite(without_cut_off(points, scores, SIZE)[0]).all()


def test_frames_with_no_pose_are_left_alone() -> None:
    points = np.full((2, sk.JOINT_COUNT, 2), np.nan)
    kept, _ = without_cut_off(points, np.zeros((2, sk.JOINT_COUNT)), SIZE)
    assert np.isnan(kept).all()


def test_measuring_again_drops_strokes_cut_off_by_the_picture() -> None:
    summary, frames = saved(8)
    poses = np.array(frames["poses"], dtype=float)
    # Put the right edge just past everyone but the last strokes, which are moved out to it.
    wide = int(poses[..., 0].max()) + 200
    moved = summary["rower"]["catches"][-3]
    poses[moved:, :, 0] += wide - poses[moved:, sk.RIGHT_HIP, 0][:, None]
    frames = {**frames, "poses": json.loads(json.dumps(poses.tolist()))}
    size = (wide, int(poses[..., 1].max()) + 200)
    whole, cut = remeasure(summary, frames)["rower"], remeasure(summary, frames, size)["rower"]
    assert len(cut["unseen"]) > len(whole["unseen"])
    assert cut["evidence"]["coverage"] < whole["evidence"]["coverage"]
    assert cut["poses"][moved] is None
    # A second pass finds nothing more to leave out.
    kept = {**frames, "poses": cut["poses"]}
    again = remeasure({**summary, "rower": cut}, kept, size)["rower"]
    assert again["evidence"]["coverage"] == pytest.approx(cut["evidence"]["coverage"])


def test_the_analysis_leaves_out_a_rower_at_the_edge() -> None:
    from test_pipeline import FPS, FakeBackend

    backend = FakeBackend(1)
    request = Request(boat_seats=1, seat=1)
    crew = np.stack(backend.points)
    height = int(np.nanmax(crew[..., 1])) + 500
    hips = crew[:, 0, sk.RIGHT_HIP, 0]
    width = int(np.median(hips))
    count = len(backend.points)
    whole = analyse(lambda i: i, count, FPS, request, backend)
    cut = analyse(lambda i: i, count, FPS, request, backend, size=(width, height))
    seen = [np.isfinite(found.rowers[0].points[:, sk.LEFT_SHOULDER, 0]).mean() for found in (whole, cut)]
    assert seen[1] < seen[0]
