"""Analyse one clip on this computer, for the desktop app.

The app starts this program with the path of a job file. Everything is kept in the clip's own
folder, so nothing here touches the database or storage. Progress goes to stdout as one JSON
object per line. Sending "cancel", or closing stdin, stops the analysis at the next frame.

`--remeasure FOLDER` measures a finished clip again from its saved joints, and `--version` says
which version of the measuring code this is. `--check VIDEO START [LENGTH]` looks at a few frames of
a video, to say whether it is filmed well enough before the long analysis.
"""

import argparse
import ctypes
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from rowvision.remeasure import NoSkeleton, remeasure, with_sides
from rowvision.version import code_version

from rowvision_worker import check, media, models
from rowvision_worker.engine import (
    ACCURATE,
    BOAT_SEATS,
    STANDARD,
    Cancelled,
    Done,
    Engine,
    NeedsTap,
    Setup,
    Tap,
    Video,
    make_engine,
)
from rowvision_worker.results import headline, split_report

FAILED_MESSAGE = "We couldn't analyse this clip. Try another clip, or send it to us."
MODELS_FAILED_MESSAGE = "We couldn't get the measuring models. Check your internet connection and try again."
NO_SKELETON_MESSAGE = (
    "This clip can't be measured again, as its video was removed. Its scores are unchanged."
)
CHECK_FAILED_MESSAGE = "We couldn't check this video. You can still analyse it."
PROGRESS_STEP = 0.01
"""Smallest change in progress worth telling the app about."""
BELOW_NORMAL_PRIORITY = 0x00004000
IDLE_PRIORITY = 0x00000040
FINISHED, NEEDS_TAP, CANCELLED, FAILED = 0, 3, 4, 1
"""Exit codes."""

log = logging.getLogger(__name__)

Send = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class DesktopJob:
    folder: Path
    source: Path | None
    """The video to cut. None when the folder already has a working copy, as on a rerun."""
    start: float
    length: float
    setup: Setup
    engine: str
    device: str
    threads: int | None = None
    """How many processor cores to use. None uses them all."""
    priority: str = "below"
    """How much the computer favours the analysis over other work: "normal", "below" or "low"."""
    model: str = STANDARD
    """Which model finds the joints: "standard", or "accurate", which takes longer."""


PRIORITIES = ("normal", "below", "low")


def parse_rig(value: Any, boat_class: str) -> tuple[str, ...] | None:
    """Each seat's side, bow seat first, or None unless it is a whole sweep boat's worth."""
    seats = BOAT_SEATS.get(boat_class)
    if seats is None or seats < 2 or not isinstance(value, list) or len(value) != seats:
        return None
    if not all(side in ("stroke", "bow") for side in value):
        return None
    return tuple(value)


def parse_job(data: dict[str, Any]) -> DesktopJob:
    tap = data.get("tap")
    source = data.get("source")
    return DesktopJob(
        folder=Path(data["folder"]),
        source=Path(source) if source else None,
        start=float(data.get("start", 0)),
        length=float(data.get("length", media.SECTION_SECONDS)),
        setup=Setup(
            boat_class=data["boat_class"],
            side=data["side"],
            seat=int(data["seat"]),
            tap=Tap(float(tap["t"]), float(tap["x"]), float(tap["y"])) if tap else None,
            scope="crew" if data.get("scope") == "crew" else "seat",
            coach=data.get("coach") is True and data.get("scope") == "crew",
            rig=parse_rig(data.get("rig"), data["boat_class"]),
        ),
        engine=data.get("engine", "real"),
        device=data.get("device", "cpu"),
        threads=_threads(data.get("threads")),
        priority=data["priority"] if data.get("priority") in PRIORITIES else "below",
        model=ACCURATE if data.get("model") == ACCURATE else STANDARD,
    )


def _threads(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 256 else None


def write_json(path: Path, value: Any) -> None:
    """Write beside the target first, so a crash never leaves half a file."""
    part = path.with_suffix(".part")
    part.write_text(json.dumps(value, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    part.replace(path)


def prepare(job: DesktopJob, send: Send) -> Video:
    """Make the working copy, or reuse the one already in the folder."""
    copy = job.folder / "working.mp4"
    facts = job.folder / "video.json"
    if copy.exists() and facts.exists():
        saved = json.loads(facts.read_text(encoding="utf-8"))
        return Video(copy, saved["fps"], saved["frames"], saved["width"], saved["height"])
    if job.source is None:
        raise FileNotFoundError("This clip has no video left to analyse")
    send({"event": "stage", "stage": "Preparing your video", "progress": None})
    part = job.folder / "working.part.mp4"
    made = media.make_working_copy(job.source, part, job.start, job.length)
    part.replace(copy)
    saved = {
        "fps": float(made.fps),
        "frames": made.frames,
        "width": made.width,
        "height": made.height,
        "duration": made.duration,
        "filmed_at": made.filmed_at.isoformat() if made.filmed_at else None,
    }
    write_json(facts, saved)
    return Video(copy, saved["fps"], made.frames, made.width, made.height)


def progress_sender(send: Send) -> Callable[[str, float | None], None]:
    """Pass on new stages and real movement, as the engine reports every frame."""
    last: tuple[str, float | None] = ("", None)

    def report(stage: str, progress: float | None) -> None:
        nonlocal last
        moved = progress is None or last[1] is None or abs(progress - last[1]) >= PROGRESS_STEP
        if stage != last[0]:
            log.info("stage: %s", stage)
        if stage != last[0] or moved:
            last = (stage, progress)
            send({"event": "stage", "stage": stage, "progress": progress})

    return report


def run(job: DesktopJob, engine: Engine, send: Send, stopped: Callable[[], bool]) -> int:
    job.folder.mkdir(parents=True, exist_ok=True)
    (job.folder / "pause.json").unlink(missing_ok=True)
    setup = job.setup
    log.info(
        "engine %s on %s, %s model, threads %s, priority %s: %s, %s %s seat %d, rig %s, tap %s",
        code_version(), job.device, job.model, job.threads or "all", job.priority, setup.boat_class,
        setup.scope,
        "coach" if setup.coach else "athlete", setup.seat, ",".join(setup.rig) if setup.rig else "none",
        "yes" if setup.tap else "no",
    )
    started = time.monotonic()
    try:
        video = prepare(job, send)
        log.info(
            "working copy: %d frames at %.4f fps, %dx%d, from %.1f s for up to %.1f s",
            video.frames, video.fps, video.width, video.height, job.start, job.length,
        )
        if stopped():
            raise Cancelled
        outcome = engine.run(video, job.setup, progress_sender(send), stopped)
        if isinstance(outcome, NeedsTap):
            write_json(job.folder / "pause.json", outcome.pause)
            log.info("waiting for a tap after %.0f s", time.monotonic() - started)
            send({"event": "needs_tap", "pause": outcome.pause})
            return NEEDS_TAP
        save(job.folder, outcome, send)
        log.info("finished in %.0f s", time.monotonic() - started)
        return FINISHED
    except Cancelled:
        log.info("cancelled after %.0f s", time.monotonic() - started)
        send({"event": "cancelled"})
        return CANCELLED
    except Exception:  # noqa: BLE001 - the app needs a message, not a traceback
        log.exception("analysis failed")
        send({"event": "failed", "message": FAILED_MESSAGE})
        return FAILED


def save(folder: Path, done: Done, send: Send) -> None:
    summary, frames = split_report(done.report)
    write_json(folder / "frames.json", frames)
    write_json(folder / "summary.json", {"version": done.version, **summary})
    accuracy, band, overall = headline(summary)
    log.info(
        "result: accuracy %s, band %s, overall %s, warnings %s",
        accuracy, band, overall, summary.get("warnings"),
    )
    send({"event": "done", "version": done.version, "accuracy": accuracy, "band": band, "overall": overall})


def _with_job_sides(folder: Path, summary: dict[str, Any]) -> dict[str, Any]:
    """Fill in each rower's side and the pose model from the job, for clips analysed before the
    result kept them."""
    try:
        job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return summary
    if not isinstance(job, dict):
        return summary
    if "pose_model" not in summary and isinstance(job.get("model"), str):
        # Without it, measuring again skips the unsure-leg check the larger model needs (issue 249).
        summary = {**summary, "pose_model": job["model"]}
    try:
        rig = parse_rig(job.get("rig"), str(job.get("boat_class")))
        filled: dict[str, Any] = with_sides(summary, int(job["seat"]), str(job["side"]), rig)
        return filled
    except (ValueError, KeyError, TypeError):
        return summary


def _frame_size(folder: Path) -> tuple[int, int] | None:
    """Return the working copy's width and height, or None if they were not kept."""
    try:
        facts = json.loads((folder / "video.json").read_text(encoding="utf-8"))
        return int(facts["width"]), int(facts["height"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def measure_again(folder: Path, send: Send) -> int:
    """Measure a finished clip again from its saved joints, which takes seconds, not minutes."""
    try:
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        saved = folder / "frames.json"
        frames = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
        report = remeasure(_with_job_sides(folder, summary), frames, _frame_size(folder))
    except NoSkeleton:
        send({"event": "failed", "message": NO_SKELETON_MESSAGE})
        return FAILED
    except Exception:  # noqa: BLE001 - the app needs a message, not a traceback
        log.exception("could not measure again")
        send({"event": "failed", "message": FAILED_MESSAGE})
        return FAILED
    save(folder, Done(report, code_version()), send)
    return FINISHED


def watch_input(stream: TextIO, stop: threading.Event) -> None:
    """Stop on "cancel", or when the app goes away and stdin closes."""
    for line in stream:
        if line.strip() == "cancel":
            break
    stop.set()


def lower_priority(priority: str = "below") -> None:
    """Analysis can take many minutes, so other programs come first unless full speed is asked for."""
    if priority == "normal":
        return
    if sys.platform == "win32":
        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        wanted = IDLE_PRIORITY if priority == "low" else BELOW_NORMAL_PRIORITY
        kernel.SetPriorityClass(kernel.GetCurrentProcess(), wanted)
    else:
        os.nice(19 if priority == "low" else 10)


def send_line(event: dict[str, Any]) -> None:
    print(json.dumps(event, allow_nan=False), flush=True)


def models_main(args: list[str]) -> int:
    """`--models status` says whether the models are there. `--models fetch` gets them, with progress."""
    folder = models.checkpoints_dir()
    if args == ["status"]:
        send_line(models.status(folder))
        return FINISHED
    if args != ["fetch"]:
        send_line({"event": "failed", "message": MODELS_FAILED_MESSAGE})
        return FAILED
    stop = threading.Event()
    threading.Thread(target=watch_input, args=(sys.stdin, stop), daemon=True).start()
    try:
        models.fetch(folder, send_line, stop.is_set, os.environ.get("ROWVISION_MODELS_BASE") or None)
    except models.Cancelled:
        send_line({"event": "cancelled"})
        return CANCELLED
    except models.ModelError as error:
        send_line({"event": "failed", "message": str(error)})
        return FAILED
    except Exception:  # noqa: BLE001 - the app needs a message, not a traceback
        log.exception("could not get the models")
        send_line({"event": "failed", "message": MODELS_FAILED_MESSAGE})
        return FAILED
    send_line({"event": "done"})
    return FINISHED


def check_video(args: list[str], send: Send) -> int:
    """Only advice, so any problem is a plain "failed" and the app carries on without it."""
    try:
        source, start, *rest = args
        length = float(rest[0]) if rest else None
        # Finding the joints would otherwise start a large download that nobody asked for.
        if not models.status(models.checkpoints_dir())["standard_ready"]:
            send({"event": "failed", "message": CHECK_FAILED_MESSAGE})
            return FAILED
        lower_priority()
        from rowvision.pose import RtmBackend

        send(check.check(Path(source), float(start), length, RtmBackend()))
    except Exception:  # noqa: BLE001 - the app needs a message, not a traceback
        log.exception("could not check the video")
        send({"event": "failed", "message": CHECK_FAILED_MESSAGE})
        return FAILED
    return FINISHED


def main(argv: list[str] | None = None) -> int:
    arguments_given = sys.argv[1:] if argv is None else argv
    if arguments_given[:1] == ["--models"]:
        logging.basicConfig(level=logging.INFO, stream=sys.stderr)
        return models_main(arguments_given[1:])
    if arguments_given[:1] == ["--version"]:
        send_line({"event": "version", "version": code_version()})
        return FINISHED
    if arguments_given[:1] == ["--remeasure"] and len(arguments_given) == 2:
        logging.basicConfig(level=logging.INFO, stream=sys.stderr)
        return measure_again(Path(arguments_given[1]), send_line)
    if arguments_given[:1] == ["--check"]:
        logging.basicConfig(level=logging.INFO, stream=sys.stderr)
        return check_video(arguments_given[1:], send_line)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", type=Path, help="Path of the job file")
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        job = parse_job(json.loads(arguments.job.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError):
        log.exception("could not read the job")
        send_line({"event": "failed", "message": FAILED_MESSAGE})
        return FAILED
    lower_priority(job.priority)
    stop = threading.Event()
    threading.Thread(target=watch_input, args=(sys.stdin, stop), daemon=True).start()
    return run(job, make_engine(job.engine, job.device, job.threads, job.model), send_line, stop.is_set)


if __name__ == "__main__":
    sys.exit(main())
