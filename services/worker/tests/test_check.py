import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from rowvision import skeleton as sk

from rowvision_worker import check, desktop, media, models
from rowvision_worker.check import Kind, Sample
from rowvision_worker.media import Facts

SIZE = (1280, 720)
LENGTH = 24.0


def person(x: float = 600, trunk: float = 80, shoulders: float = 5, y: float = 300) -> np.ndarray:
    """A rower whose trunk and shoulder width say how near and how side-on the camera is."""
    points = np.full((17, 2), (x, y), dtype=float)
    points[sk.LEFT_SHOULDER], points[sk.RIGHT_SHOULDER] = (x - shoulders / 2, y), (x + shoulders / 2, y)
    points[sk.LEFT_HIP] = points[sk.RIGHT_HIP] = (x, y + trunk)
    points[[sk.LEFT_ANKLE, sk.RIGHT_ANKLE]] = (x + trunk, y + trunk)
    return points


def look(*people: np.ndarray, sure: float = 0.9) -> Sample:
    points = np.array(people).reshape(-1, 17, 2)
    return check.look(1.0, points, np.full(points.shape[:2], sure), SIZE)


def test_a_big_side_on_rower_is_good() -> None:
    sample = look(person())
    assert sample.kind is Kind.GOOD
    assert sample.trunk_px == pytest.approx(80)
    left, top, right, bottom = sample.people[0].box
    assert (left, right) == pytest.approx((597.5 / 1280, 680 / 1280))
    assert (top, bottom) == pytest.approx((300 / 720, 380 / 720))


def test_nobody_in_the_picture() -> None:
    assert look().kind is Kind.NOBODY
    assert look(person(), sure=0.1).kind is Kind.NOBODY


def test_tiny_rowers_are_too_small() -> None:
    assert look(person(trunk=12, shoulders=1), person(700, trunk=11, shoulders=1)).kind is Kind.SMALL


def test_rowers_seen_from_the_end_are_end_on() -> None:
    assert look(person(shoulders=58)).kind is Kind.END_ON


def test_a_boat_seen_from_its_quarter_is_not_made_side_on_by_its_nearest_rower() -> None:
    crew = [person(300, trunk=100, shoulders=70), person(500, trunk=70, shoulders=49), person(640, trunk=64, shoulders=45)]
    assert look(*crew).kind is Kind.END_ON


def test_rowers_cut_off_by_the_edge() -> None:
    sample = look(person(2), person(1278), person())
    assert sample.kind is Kind.CUT_OFF
    assert [one.cut_off for one in sample.people] == [True, True, False]
    assert look(person(2), person(500), person(800)).kind is Kind.GOOD


def test_other_boats_far_away_are_left_out() -> None:
    sample = look(person(), person(200, trunk=20))
    assert len(sample.people) == 1
    assert sample.trunk_px == pytest.approx(80)


def samples(kinds: str) -> list[Sample]:
    names = {"g": Kind.GOOD, "s": Kind.SMALL, "e": Kind.END_ON, "n": Kind.NOBODY}
    each = LENGTH / len(kinds)
    return [
        Sample((index + 0.5) * each, names[k], *((None, None) if k == "n" else (50.0, 20.0)))
        for index, k in enumerate(kinds)
    ]


@pytest.mark.parametrize(
    ("kinds", "best", "verdict"),
    [
        ("gggggggggggg", None, "good"),
        ("ssssgggggggg", (8.0, 24.0), "good"),
        ("ssggggggeeee", (4.0, 16.0), "end_on"),
        ("ssgggggggeee", (4.0, 18.0), "good"),
        # One odd frame is not a part of the video, unless it is at either end.
        ("gggggegggggg", None, "good"),
        ("ggggggggggge", (0.0, 22.0), "good"),
        # Three frames of six seconds hold too few strokes to suggest.
        ("eeeeggeeeeee", None, "end_on"),
        ("nnnnnnnnnnnn", None, "nobody"),
    ],
)
def test_the_advice_and_the_best_part(kinds: str, best: tuple[float, float] | None, verdict: str) -> None:
    answer = check.report(samples(kinds), LENGTH)
    assert answer["verdict"] == verdict
    assert answer["best"] == (None if best is None else {"start": best[0], "end": best[1]})
    json.dumps(answer, allow_nan=False)


class OnePerson:
    def detect(self, frame: Any) -> np.ndarray:
        return np.array([[0, 0, 10, 10]], dtype=float)

    def estimate(self, frame: Any, boxes: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return person()[None], np.full((1, 17), 0.9)


@pytest.fixture
def forty_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    facts = Facts(width=1280, height=720, fps=Fraction(30), frames=1200, duration=40.0, filmed_at=None)
    monkeypatch.setattr(media, "probe", lambda source: facts)


def test_the_frames_are_spread_over_the_section_chosen(forty_seconds: None) -> None:
    asked: list[float] = []

    def read(source: Path, seconds: float) -> Any:
        asked.append(seconds)
        return None if seconds > 21 else np.zeros((720, 1280, 3), np.uint8)

    answer = check.check(Path("row.mp4"), 10, 12, OnePerson(), read)
    assert sorted(asked) == pytest.approx([10.5 + n for n in range(12)])
    assert [s["kind"] for s in answer["samples"]] == ["good"] * 11 + ["nobody"]
    assert answer["samples"][0]["t"] == pytest.approx(0.5)


def test_a_section_never_runs_past_the_end(forty_seconds: None) -> None:
    asked: list[float] = []
    check.check(Path("row.mp4"), 30, None, OnePerson(), lambda source, t: asked.append(t))
    assert max(asked) < 40


def test_a_frame_that_cannot_be_read_is_none(tmp_path: Path) -> None:
    (tmp_path / "broken.mp4").write_bytes(b"no")
    assert check.grab(tmp_path / "broken.mp4", 0) is None


def test_the_app_can_ask_for_a_check(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    asked: list[Any] = []

    def answer(source: Path, start: float, length: float | None, backend: Any) -> dict[str, Any]:
        asked.append((source, start, length))
        return {"event": "check"}

    monkeypatch.setattr(models, "status", lambda folder: {"standard_ready": True})
    monkeypatch.setattr(desktop, "lower_priority", lambda: None)
    monkeypatch.setattr("rowvision.pose.RtmBackend", lambda: None)
    monkeypatch.setattr(check, "check", answer)
    assert desktop.main(["--check", "row.mp4", "2.5"]) == desktop.FINISHED
    assert desktop.main(["--check", "row.mp4", "2.5", "20"]) == desktop.FINISHED
    assert asked == [(Path("row.mp4"), 2.5, None), (Path("row.mp4"), 2.5, 20.0)]
    assert json.loads(capsys.readouterr().out.splitlines()[0]) == {"event": "check"}


@pytest.mark.parametrize("args", [["row.mp4"], ["row.mp4", "soon"]])
def test_a_check_that_fails_says_the_clip_can_still_be_analysed(args: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert desktop.main(["--check", *args]) == desktop.FAILED
    assert "still analyse it" in json.loads(capsys.readouterr().out)["message"]


def test_a_check_never_downloads_the_models(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(models, "status", lambda folder: {"standard_ready": False})
    monkeypatch.setattr("rowvision.pose.RtmBackend", lambda: pytest.fail("would download the models"))
    assert desktop.main(["--check", "row.mp4", "0"]) == desktop.FAILED
    assert json.loads(capsys.readouterr().out)["event"] == "failed"
