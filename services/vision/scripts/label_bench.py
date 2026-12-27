"""Score the engine's joints against every hand-labelled frame, in one table.

The labels stay in the private folder, in four sets made at different times. Each names a clip, a
rower and a frame, with the joints on the side nearest the camera clicked by hand. The joints
compared are the ones saved with each clip's result, so this takes seconds and runs no models.

    python scripts/label_bench.py --private ../../private --clips CLIPS --drone RUNS [--json out.json]

Body angle is read three ways: "body" from the middle of both shoulders and both hips, as the engine
reads it, "near" from the near side alone, and "shown" with the engine's camera corrections on. The
clicks are on the near side, so they favour "near": a win for it here is not proof.

Clips named in `held-out.json` in the private folder are reported apart. Never tune on those.
"""

import argparse
import json
import statistics
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from knee_bench import _poses, _results

from rowvision import skeleton as sk
from rowvision.framing import without_cut_off
from rowvision.geometry import joint_angle, lean_from_vertical
from rowvision.metrics import angle_series
from rowvision.remeasure import saved_points, saved_turns, saved_views

MEASURES = ("body", "near", "shown", "knee", "shin", "elbow")
NEAR_EVENT_FRAMES = 4
"""The first labels do not say catch or finish, so it is taken from the nearest marked one."""
MATCH_TRUNKS = 1.0
"""A label further than this from the saved pose is on a different rower, and is counted apart."""


@dataclass
class Label:
    group: str
    clip: str
    seat: int
    frame: int
    kind: str
    facing: int
    clicks: dict[str, np.ndarray]
    points: np.ndarray
    """The saved joints of this rower on every frame."""
    shown: np.ndarray
    side: str
    cut_off: bool = False
    errors: dict[str, float] = field(default_factory=dict)
    trunk: float = float("nan")


class Clips:
    """The saved results of clips, each read once."""

    def __init__(self) -> None:
        self._read: dict[Path, tuple[dict[str, Any], dict[str, Any], tuple[int, int]]] = {}
        self._rowers: dict[tuple[Path, int], tuple[np.ndarray, np.ndarray, np.ndarray, str]] = {}

    def rower(self, folder: Path, seat: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, str]:
        """Return the joints, those kept by the edge check, the body angle shown, and the side."""
        key = (folder, seat)
        if key not in self._rowers:
            if folder not in self._read:
                facts = json.loads((folder / "video.json").read_text())
                self._read[folder] = (
                    json.loads((folder / "summary.json").read_text()),
                    json.loads((folder / "frames.json").read_text()),
                    (facts["width"], facts["height"]),
                )
            summary, frames, size = self._read[folder]
            crew = summary.get("crew") or [summary["rower"]]
            rower = next((r for r in crew if r["seat"] == seat), summary["rower"])
            poses = ((frames.get("crew") or {}).get(str(seat)) or {}).get("poses") or frames["poses"]
            count = int(summary["frames"])
            points, scores = saved_points(poses, count)
            kept, _ = without_cut_off(points, scores, size)
            views = saved_views(frames.get("views"), summary.get("view_deg"), count)
            angles = angle_series(
                points, summary["facing"], views, rower.get("side"), saved_turns(frames.get("turns"), count)
            )
            self._rowers[key] = points, kept, angles.trunk_lean, rower.get("side") or "unknown"
        return self._rowers[key]


def folder_of(record: dict[str, Any], clips: Path, drone: Path, fallback: str) -> Path:
    named = record.get("folder")
    if named:
        root, _, rest = str(named).lstrip("/").partition("/")
        return (drone if root == "drone" else clips) / rest
    return next(clips.glob(f"{record.get('cid') or fallback}*"))


def zoomed(private: Path, clips: Path, drone: Path, saved: Clips) -> Iterable[Label]:
    """Yield the three close-up sets, whose clicks are in zoomed crops of the frame."""
    for group, fallback in (("leg-labels", ""), ("leg-labels-2", ""), ("olympic-four-labels", "b83e3134")):
        labels = json.loads((private / group / "labels.json").read_text())
        for record in json.loads((private / group / "frames.json").read_text()):
            label = labels.get(record["id"])
            if label is None or label.get("unsure"):
                continue
            corner = np.array([record["x0"], record["y0"]])
            clicks = {
                mark["joint"]: np.array([mark["x"], mark["y"]]) / record["zoom"] + corner
                for mark in label["marks"]
                if mark["x"] is not None
            }
            folder = folder_of(record, clips, drone, fallback)
            points, kept, shown, side = saved.rower(folder, record["seat"])
            frame = record["frame"]
            yield Label(
                group, record.get("clip") or "olympic-four", record["seat"], frame, record["kind"],
                record["facing"], clicks, points, shown, side,
                cut_off=bool(np.isfinite(points[frame]).all() and not np.isfinite(kept[frame]).all()),
            )  # fmt: skip


def first_set(private: Path) -> Iterable[Label]:
    """Yield the first labels, of small rowers in phone clips."""
    results = _results(private)
    for key, record in json.loads((private / "labels" / "labels.json").read_text()).items():
        clip, seat, frame = key.rsplit("#", 2)
        result = results.get((clip, int(seat)))
        if result is None:
            continue
        points, _ = _poses(result)
        rower, at = result["rower"], int(frame)
        gaps = {
            kind: min((abs(at - marked) for marked in rower[marks]), default=NEAR_EVENT_FRAMES + 1)
            for kind, marks in (("catch", "catches"), ("finish", "finishes"))
        }
        kind = min(gaps, key=lambda name: gaps[name])
        lean = rower["angles"]["trunk"]
        yield Label(
            "labels", clip, int(seat), at, kind if gaps[kind] <= NEAR_EVENT_FRAMES else "between",
            int(result["facing"]), {name: np.array(xy) for name, xy in record["clicks"].items() if xy},
            points, np.array([np.nan if value is None else value for value in lean]),
            rower.get("side") or (result.get("settings") or {}).get("side") or "unknown",
        )  # fmt: skip


def score(label: Label) -> bool:
    """Fill in the errors, in degrees. Returns False when there is no pose to compare."""
    pose, clicks, facing = label.points[label.frame], label.clicks, label.facing
    if not np.isfinite(pose[sk.FIRST_BODY:]).all():
        return False
    truth: dict[str, float] = {}
    found: dict[str, float] = {}
    hip, knee, ankle = sk.near_leg(pose, facing)
    shoulder, elbow, wrist = sk.near_arm(pose, facing)
    if "shoulder" in clicks and "hip" in clicks:
        label.trunk = float(np.linalg.norm(clicks["shoulder"] - clicks["hip"]))
        centre = (clicks["shoulder"] + clicks["hip"]) / 2
        middle = (sk.shoulders(pose) + sk.hips(pose)) / 2
        if np.linalg.norm(centre - middle) > MATCH_TRUNKS * label.trunk:
            return False
        lean = float(lean_from_vertical(clicks["hip"], clicks["shoulder"], facing))
        truth |= dict.fromkeys(("body", "near", "shown"), lean)
        found["body"] = float(lean_from_vertical(sk.hips(pose), sk.shoulders(pose), facing))
        found["near"] = float(lean_from_vertical(hip, shoulder, facing))
        found["shown"] = float(label.shown[label.frame])
    if all(name in clicks for name in ("hip", "knee", "ankle")):
        truth["knee"] = float(joint_angle(clicks["hip"], clicks["knee"], clicks["ankle"]))
        found["knee"] = float(joint_angle(hip, knee, ankle))
        truth["shin"] = float(lean_from_vertical(clicks["ankle"], clicks["knee"], facing))
        found["shin"] = float(lean_from_vertical(ankle, knee, facing))
    if all(name in clicks for name in ("shoulder", "elbow", "wrist")):
        truth["elbow"] = float(joint_angle(clicks["shoulder"], clicks["elbow"], clicks["wrist"]))
        found["elbow"] = float(joint_angle(shoulder, elbow, wrist))
    label.errors = {
        name: value - truth[name] for name, value in found.items() if np.isfinite(value - truth[name])
    }
    return bool(label.errors)


def size_band(label: Label) -> str:
    if not np.isfinite(label.trunk):
        return "trunk unknown"
    return "trunk under 28 px" if label.trunk < 28 else "trunk 28-60 px" if label.trunk < 60 else "trunk 60 px and up"


def row(name: str, labels: list[Label]) -> dict[str, Any]:
    out: dict[str, Any] = {"name": name, "frames": len(labels)}
    for measure in MEASURES:
        errors = [label.errors[measure] for label in labels if measure in label.errors]
        if errors:
            out[measure] = {
                "n": len(errors),
                "median": round(statistics.median(map(abs, errors)), 1),
                "signed": round(statistics.mean(errors), 1),
                "within_5": round(100 * sum(abs(e) <= 5 for e in errors) / len(errors)),
            }
    return out


def table(rows: list[dict[str, Any]]) -> str:
    lines = [
        "Typical error in degrees (share within 5). n is frames.",
        f"{'':34}{'n':>4}" + "".join(f"{name:>13}" for name in MEASURES),
    ]
    for item in rows:
        cells = "".join(
            f"{item[name]['median']:>7.1f} ({item[name]['within_5']:>2}%)" if name in item else f"{'-':>13}"
            for name in MEASURES
        )
        lines.append(f"{item['name'][:33]:34}{item['frames']:>4}{cells}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--private", type=Path, required=True)
    parser.add_argument("--clips", type=Path, required=True, help="The desktop app's clips folder")
    parser.add_argument("--drone", type=Path, required=True, help="The folder of runs on the drone clip")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()

    saved = Clips()
    every = [*first_set(args.private), *zoomed(args.private, args.clips, args.drone, saved)]
    labels = [label for label in every if score(label)]
    held = args.private / "held-out.json"
    apart = set(json.loads(held.read_text())) if held.exists() else set()

    groups: list[tuple[str, Callable[[Label], str]]] = [
        ("moment", lambda label: label.kind),
        ("size", size_band),
        ("side", lambda label: f"{label.side}, catch" if label.kind == "catch" else ""),
        ("set", lambda label: label.group),
        ("clip", lambda label: f"{label.clip}{' (held out)' if label.clip in apart else ''}"),
    ]
    rows = [row("all", labels)]
    rows.append(row("to tune on", [label for label in labels if label.clip not in apart]))
    rows.append(row("held out", [label for label in labels if label.clip in apart]))
    for _, key in groups:
        for name in sorted({key(label) for label in labels} - {""}):
            rows.append(row(name, [label for label in labels if key(label) == name]))
    print(table(rows))
    print(
        f"{len(every) - len(labels)} labelled frames had no matching pose. "
        f"{sum(label.cut_off for label in labels)} scored frames lose a joint to the edge check."
    )
    if args.json:
        args.json.write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
