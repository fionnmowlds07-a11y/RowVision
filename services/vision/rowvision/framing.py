"""Leave out joints the picture cuts off.

A rower half out of shot still gets a full set of joints, as the pose model squeezes the ones it
cannot see up against the edge of the picture. Their confidence does not reliably show it.
"""

import numpy as np

from rowvision import skeleton as sk
from rowvision.skeleton import FloatArray

EDGE_MARGIN_TRUNKS = 0.1
"""How near the edge of the picture a joint may sit, in the rower's own trunk lengths."""
TRUNK_JOINTS = [sk.LEFT_SHOULDER, sk.RIGHT_SHOULDER, sk.LEFT_HIP, sk.RIGHT_HIP]


def without_cut_off(
    points: FloatArray, scores: FloatArray, size: tuple[int, int]
) -> tuple[FloatArray, FloatArray]:
    """Return the joints without those at the edge of a picture of this width and height.

    A shoulder or hip at the edge takes the whole pose with it. On nine real clips the body angle on
    those frames was over 10 degrees from the rower's usual one at that point of the stroke 33% of
    the time, against 7% on frames clear of the edge. With only an arm or leg at the edge it was
    about 20%, so that joint goes and the rest stays (issue 269).
    """
    trunk = np.linalg.norm(sk.shoulders(points) - sk.hips(points), axis=-1)
    if not np.isfinite(trunk).any():
        return points, scores
    margin = EDGE_MARGIN_TRUNKS * float(np.nanmedian(trunk))
    last = np.array(size, dtype=float) - 1
    with np.errstate(invalid="ignore"):
        cut = ((points < margin) | (points > last - margin)).any(axis=-1)
    # A head at the edge does no harm, as no angle is read from it.
    cut[:, : sk.FIRST_BODY] = False
    cut[cut[:, TRUNK_JOINTS].any(axis=1)] = True
    if not cut.any():
        return points, scores
    kept, sure = points.copy(), scores.copy()
    kept[cut], sure[cut] = np.nan, 0
    return kept, sure
