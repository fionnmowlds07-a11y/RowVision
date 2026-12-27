"""A quick look at a video before the long analysis: is it filmed well enough to measure?

A dozen frames across the chosen section are enough to see rowers who are too small, cut off by the
edge, or filmed from in front or behind. It takes seconds and only gives advice: the analysis itself
decides what can be scored.
"""

import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import numpy as np
from rowvision import skeleton as sk
from rowvision.boats import MIN_ANALYSIS_TRUNK_PX
from rowvision.framing import without_cut_off
from rowvision.pipeline import MIN_KNEE_TRUNK_PX
from rowvision.pose import PoseBackend
from rowvision.shots import OBLIQUE_LIMIT_DEG, SIDE_ON_LIMIT_DEG
from rowvision.skeleton import FloatArray
from rowvision.view import SHOULDER_TO_TRUNK_RATIO

from rowvision_worker import media

SAMPLES = 12
READERS = 3
SAME_BOAT_SIZE = 0.6
"""Anyone smaller than this share of the biggest person is taken to be in another boat or on the bank."""
MIN_CONFIDENCE = 0.3
MIN_PEOPLE_SHARE = 0.5
MIN_BEST_SECONDS = 8.0
"""Shorter than this holds too few strokes to be worth suggesting."""


class Kind(StrEnum):
    GOOD = "good"
    SMALL = "small"
    CUT_OFF = "cut_off"
    END_ON = "end_on"
    NOBODY = "nobody"


@dataclass(frozen=True)
class Person:
    box: tuple[float, float, float, float]
    """Left, top, right and bottom, as shares of the picture."""
    cut_off: bool


@dataclass(frozen=True)
class Sample:
    seconds: float
    kind: Kind
    trunk_px: float | None = None
    view_deg: float | None = None
    people: tuple[Person, ...] = ()


def _view_deg(points: FloatArray) -> float:
    """Return the camera's angle from side-on in one frame, from 0 to 90.

    As `rowvision.view.estimate_view_deg`, which sees each rower sit upright at some point in two
    seconds. One frame may catch them leaning, so the trunk is measured along its length. Each rower
    is read on their own and the middle one taken: together, the near rowers' long trunks make a boat
    seen from its quarter look side-on.
    """
    apart = np.abs(points[:, sk.LEFT_SHOULDER, 0] - points[:, sk.RIGHT_SHOULDER, 0])
    trunks = np.linalg.norm(sk.shoulders(points) - sk.hips(points), axis=-1)
    ratio = apart / (SHOULDER_TO_TRUNK_RATIO * np.maximum(trunks, 1e-6))
    return float(np.degrees(np.median(np.arcsin(np.clip(ratio, 0, 1)))))


def look(seconds: float, points: FloatArray, scores: FloatArray, size: tuple[int, int]) -> Sample:
    """Judge one frame from everyone found in it."""
    if len(points):
        sure = scores[:, sk.FIRST_BODY :].mean(axis=1) >= MIN_CONFIDENCE
        points, scores = points[sure], scores[sure]
    if len(points) == 0:
        return Sample(seconds, Kind.NOBODY)
    trunks = np.linalg.norm(sk.shoulders(points) - sk.hips(points), axis=-1)
    crew = trunks >= SAME_BOAT_SIZE * trunks.max()
    points, scores, trunks = points[crew], scores[crew], trunks[crew]
    kept, _ = without_cut_off(points, scores, size)
    whole = np.isfinite(kept[:, sk.FIRST_BODY :]).all(axis=(1, 2))
    # A rower the edge cuts through says nothing true about size or camera angle.
    clear = points[whole] if whole.any() else points
    trunk = float(np.median(trunks[whole] if whole.any() else trunks))
    view = _view_deg(clear)
    scale = np.array([*size, *size], dtype=float)
    boxes = np.clip(np.concatenate([points.min(axis=1), points.max(axis=1)], axis=1) / scale, 0, 1)
    people = tuple(Person(tuple(box.tolist()), not seen) for box, seen in zip(boxes, whole, strict=True))
    if trunk < MIN_ANALYSIS_TRUNK_PX:
        kind = Kind.SMALL
    elif view > OBLIQUE_LIMIT_DEG:
        kind = Kind.END_ON
    elif whole.mean() < MIN_PEOPLE_SHARE:
        kind = Kind.CUT_OFF
    else:
        kind = Kind.GOOD
    return Sample(seconds, kind, trunk, view, people)


def _steady(kinds: list[Kind]) -> list[Kind]:
    """One odd frame between two that agree is a passing misreading, not a part of the video."""
    return [
        before if index and before == after else kind
        for index, (before, kind, after) in enumerate(
            zip([kinds[0], *kinds], kinds, [*kinds[1:], kinds[-1]], strict=False)
        )
    ]


def best_part(samples: list[Sample], length: float) -> tuple[float, float] | None:
    """Return the longest stretch of good frames, or None when it is all good or none is long enough."""
    kinds = _steady([sample.kind for sample in samples])
    if all(kind is Kind.GOOD for kind in kinds):
        return None
    each = length / len(samples)
    best, start = (0, 0), 0
    for index in range(len(samples) + 1):
        if index == len(samples) or kinds[index] is not Kind.GOOD:
            if index - start > best[1] - best[0]:
                best = (start, index)
            start = index + 1
    part = best[0] * each, best[1] * each
    return part if part[1] - part[0] >= MIN_BEST_SECONDS else None


def report(samples: list[Sample], length: float) -> dict[str, Any]:
    """Return the check as the app reads it. Times are in seconds from the start of the section."""
    seen = [s for s in samples if s.trunk_px is not None and s.view_deg is not None]
    faults = [s.kind for s in samples if s.kind is not Kind.GOOD]
    worst = max(faults, key=faults.count, default=Kind.GOOD)
    trunk = float(np.median([s.trunk_px for s in seen])) if seen else None
    view = float(np.median([s.view_deg for s in seen])) if seen else None
    part = best_part(samples, length)
    return {
        "event": "check",
        # The advice is about the video as a whole, so a few poor frames do not change it.
        "verdict": Kind.GOOD if len(faults) * 2 < len(samples) else worst,
        "trunk_px": trunk,
        "legs_readable": trunk is not None and trunk >= MIN_KNEE_TRUNK_PX,
        "view_deg": view,
        "side_on": view is not None and view <= SIDE_ON_LIMIT_DEG,
        "best": None if part is None else {"start": part[0], "end": part[1]},
        "samples": [
            {
                "t": s.seconds,
                "kind": s.kind,
                "people": [{"box": list(person.box), "cut_off": person.cut_off} for person in s.people],
            }
            for s in samples
        ],
    }


def grab(source: Path, seconds: float) -> Any:
    """Return the frame at a time, turned the right way up as ffmpeg does, or None if there is none."""
    import cv2

    found = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{seconds:.3f}", "-i", str(source), "-frames:v", "1",
         "-f", "image2pipe", "-c:v", "bmp", "-"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
    )  # fmt: skip
    if found.returncode or not found.stdout:
        return None
    return cv2.imdecode(np.frombuffer(found.stdout, np.uint8), cv2.IMREAD_COLOR)


def check(
    source: Path,
    start: float,
    length: float | None,
    backend: PoseBackend,
    read: Callable[[Path, float], Any] = grab,
) -> dict[str, Any]:
    """Look at a section of a video. Without a length it is the first minute, as the analysis takes."""
    left = max(media.probe(source).duration - start, 0.0)
    length = min(left, media.SECTION_SECONDS if length is None else length)
    times = [(index + 0.5) * length / SAMPLES for index in range(SAMPLES)]
    samples = []
    with ThreadPoolExecutor(READERS) as pool:
        for seconds, image in zip(times, pool.map(lambda t: read(source, start + t), times), strict=True):
            if image is None:
                samples.append(Sample(seconds, Kind.NOBODY))
                continue
            points, scores = backend.estimate(image, backend.detect(image))
            samples.append(look(seconds, points, scores, (image.shape[1], image.shape[0])))
    return report(samples, length)
