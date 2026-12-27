import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { drawAngles, drawPose, makeScene, type Scene } from "@/app/clips/[id]/draw";
import { compareRowers, type Comparison } from "@/lib/compare";
import { formatValue } from "@/lib/logic";
import type { FrameData, Rower } from "@/lib/result";
import { clipUrl, type ClipDetail } from "../shared/bridge";
import { beatsOf, followCrops, inStep, momentAt, nextCatch, pairBeats, type Crop } from "./in-step";
import { PAIR_COLOURS } from "./rower-stats";
import styles from "./side-by-side.module.css";

export type SideRower = { clip: ClipDetail; rower: Rower; name: string; detail: string };

const PICTURE = { width: 960, height: 720 };
const SPEEDS = [[1, "Full"], [0.5, "Half"], [0.25, "Quarter"]] as const;
/** Further out than this and a clip jumps to its place instead of catching up. */
const JUMP_SECONDS = 0.25;
const SHOWN = ["catch_lean_deg", "finish_lean_deg", "drive_s"];

/** Two rowers playing in step, with what differs between them underneath. */
export function SideBySide({ pair }: { pair: [SideRower, SideRower] }) {
  const [first, second] = pair;
  const gone = pair.find((side) => !side.clip.hasVideo);
  const sameClip = first.clip.id === second.clip.id;
  const beats = useMemo(() => pairBeats(beatsOf(first.rower), beatsOf(second.rower), sameClip), [first.rower, second.rower, sameClip]);
  return (
    <section className="card stack" aria-labelledby="in-step-title">
      <h2 id="in-step-title" style={{ fontSize: 19 }}>Side by side</h2>
      {gone ? <p className="soft">The video of {gone.name} was removed, so there is nothing to play.</p>
        : beats.length === 0 ? <p className="soft">These two have no whole strokes to line up.</p>
          : <Player pair={pair} beats={beats} />}
      <Differences pair={pair} sameClip={sameClip} />
    </section>
  );
}

function sceneOf({ clip, rower }: SideRower, data: FrameData): Scene | null {
  const summary = clip.summary!;
  const seat = summary.crew && summary.crew.length > 1 ? data.crew?.[String(rower.seat)] : undefined;
  return makeScene(rower, seat ? { ...data, ...seat } : data, summary.facing, summary.view_deg, summary.other_side ?? []);
}

function Player({ pair, beats }: { pair: [SideRower, SideRower]; beats: ReturnType<typeof pairBeats> }) {
  const [first, second] = pair;
  const fps = useMemo<[number, number]>(() => [first.clip.summary!.fps, second.clip.summary!.fps], [first.clip, second.clip]);
  const line = useMemo(() => inStep(beats, fps), [beats, fps]);
  const videos = useRef<(HTMLVideoElement | null)[]>([null, null]);
  const clock = useRef(0);
  const [now, setNow] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [lines, setLines] = useState(true);
  const [problem, setProblem] = useState(false);
  const [data, setData] = useState<(FrameData | null)[]>([null, null]);

  const ids = [first.clip.id, second.clip.id].join("/");
  useEffect(() => {
    let live = true;
    const read = async (id: string) => (await fetch(clipUrl(id, "frames.json"))).json() as Promise<FrameData>;
    const [a, b] = ids.split("/");
    const one = read(a);
    void Promise.all([one, a === b ? one : read(b)]).then((found) => { if (live) setData(found); }, () => { if (live) setProblem(true); });
    return () => { live = false; };
  }, [ids]);

  const scenes = useMemo(() => [data[0] && sceneOf(first, data[0]), data[1] && sceneOf(second, data[1])], [data, first, second]);

  /** Puts both pictures on the whole frame nearest to a time on the shared clock. */
  const settle = useCallback((seconds: number) => {
    const next = Math.min(Math.max(seconds, 0), line.total);
    clock.current = next;
    setNow(next);
    const moment = momentAt(line, next, fps);
    videos.current.forEach((video, side) => {
      if (!video || !moment) return;
      video.pause();
      video.currentTime = (Math.round(moment.frames[side]) + 0.5) / fps[side];
    });
  }, [fps, line]);

  const stop = useCallback((seconds: number) => {
    setPlaying(false);
    settle(seconds);
  }, [settle]);

  useEffect(() => {
    if (!playing) return;
    let handle = 0;
    let last = performance.now();
    const tick = (time: number) => {
      const passed = Math.min((time - last) / 1000, 0.1);
      last = time;
      const both = videos.current;
      // While either picture is still loading, the clock waits for it.
      if (both.every((video) => video && video.readyState >= 3)) clock.current += passed * speed;
      if (clock.current >= line.total) {
        stop(line.total);
        return;
      }
      const moment = momentAt(line, clock.current, fps)!;
      both.forEach((video, side) => {
        if (!video) return;
        const behind = (moment.frames[side] + 0.5) / fps[side] - video.currentTime;
        if (Math.abs(behind) > JUMP_SECONDS && !video.seeking) video.currentTime += behind;
        // Speeding up or easing off a little keeps the two together without a visible jump.
        video.playbackRate = Math.min(Math.max(moment.rates[side] * speed + behind * 2, 0.1), 4);
        if (video.paused) void video.play().catch(() => undefined);
      });
      setNow(clock.current);
      handle = requestAnimationFrame(tick);
    };
    handle = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(handle);
  }, [fps, line, playing, speed, stop]);

  const moment = momentAt(line, now, fps)!;
  const step = line.steps[moment.step];
  const near = 0.5 / Math.min(...fps);
  const place = now - step.start < near ? "At the catch" : Math.abs(now - step.start - step.drive) < near ? "At the finish" : moment.part === "drive" ? "On the drive" : "On the recovery";
  const jump = (direction: 1 | -1) => {
    const time = nextCatch(line, clock.current, direction);
    if (time !== null) stop(time);
  };
  const at = (seconds: number) => `${(seconds / line.total) * 100}%`;

  return (
    <>
      <div className={styles.pictures}>
        {pair.map((side, index) => (
          <Picture
            key={index}
            side={side}
            colour={PAIR_COLOURS[index]}
            scene={scenes[index]}
            lines={lines}
            hold={(video) => { videos.current[index] = video; }}
            onReady={() => { if (!playing) settle(clock.current); }}
            onProblem={() => setProblem(true)}
          />
        ))}
      </div>
      {problem ? <p role="alert" className="error">One of these videos couldn&apos;t be read.</p> : null}
      <div>
        <div className={styles.lane} aria-hidden="true">
          {line.steps.map((item) => <i key={`c${item.start}`} className={styles.catchMark} style={{ left: at(item.start) }} />)}
          {line.steps.map((item) => <i key={`f${item.start}`} className={styles.finishMark} style={{ left: at(item.start + item.drive) }} />)}
          <i className={styles.cursor} style={{ left: at(now) }} />
        </div>
        <input type="range" className={styles.scrub} min={0} max={line.total} step={0.01} value={now} onChange={(event) => stop(Number(event.target.value))} aria-label="Move both videos" />
        <p className={styles.place} aria-live={playing ? "off" : "polite"}><span>Stroke {moment.step + 1} of {line.steps.length}</span><span>{place}</span></p>
      </div>
      <div className={styles.controls} role="group" aria-label="Play both videos">
        <button type="button" className="button primary" onClick={() => {
          if (playing) stop(clock.current);
          else {
            if (clock.current >= line.total - 0.02) settle(0);
            setPlaying(true);
          }
        }}>{playing ? "Pause" : "Play"}</button>
        <button type="button" className="button quiet" onClick={() => jump(-1)}>Previous catch</button>
        <button type="button" className="button quiet" onClick={() => jump(1)}>Next catch</button>
        <label className={styles.speed}>
          Speed
          <select value={speed} onChange={(event) => setSpeed(Number(event.target.value))}>
            {SPEEDS.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        </label>
        <label className={styles.toggle}>
          <input type="checkbox" checked={lines} onChange={() => setLines((old) => !old)} />
          Lines and angles
        </label>
      </div>
      <p className="soft" style={{ fontSize: 13 }}>The faster rower is slowed to match, so both reach each catch and finish together.</p>
    </>
  );
}

type PictureProps = {
  side: SideRower;
  colour: string;
  scene: Scene | null;
  lines: boolean;
  hold: (video: HTMLVideoElement | null) => void;
  onReady: () => void;
  onProblem: () => void;
};

/** One rower, cropped from their video and drawn with the frame it is really showing. */
function Picture({ side, colour, scene, lines, hold, onReady, onProblem }: PictureProps) {
  const video = useRef<HTMLVideoElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const frame = useRef(0);
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  const { fps, frames } = side.clip.summary!;
  const crops = useMemo<Crop[] | null>(() => (scene && size ? followCrops(scene.poses, size.width, size.height, fps) : null), [scene, size, fps]);

  const paint = useCallback(() => {
    const target = canvas.current?.getContext("2d");
    if (!target || !video.current || !size || video.current.readyState < 2) return;
    const crop = crops?.[Math.min(frame.current, crops.length - 1)] ?? { x: 0, y: 0, ...size };
    const scale = Math.min(PICTURE.width / crop.width, PICTURE.height / crop.height);
    target.setTransform(1, 0, 0, 1, 0, 0);
    target.fillStyle = "#000";
    target.fillRect(0, 0, PICTURE.width, PICTURE.height);
    target.setTransform(scale, 0, 0, scale, -crop.x * scale, -crop.y * scale);
    target.drawImage(video.current, 0, 0, size.width, size.height);
    // Which frame is really on screen, for the tests.
    canvas.current?.setAttribute("data-frame", String(frame.current));
    if (!scene || !lines) return;
    drawPose(target, scene, frame.current, 3.8 / scale, colour);
    drawAngles(target, scene, frame.current, 2.2 / scale);
  }, [colour, crops, lines, scene, size]);

  useEffect(() => {
    const element = video.current;
    if (!element) return;
    paint();
    const shown: VideoFrameRequestCallback = (_, facts) => {
      // Rounded, not floored: a phone clip's frame times can sit up to a quarter of a frame early.
      frame.current = Math.min(Math.max(Math.round(facts.mediaTime * fps), 0), frames - 1);
      paint();
      handle = element.requestVideoFrameCallback(shown);
    };
    let handle = element.requestVideoFrameCallback(shown);
    // A new frame can arrive before there is anything to draw it with, so it is drawn again once the move is over.
    element.addEventListener("seeked", paint);
    return () => {
      element.cancelVideoFrameCallback(handle);
      element.removeEventListener("seeked", paint);
    };
  }, [fps, frames, paint]);

  return (
    <figure className={styles.side}>
      <figcaption><i style={{ background: colour }} aria-hidden="true" /><strong>{side.name}</strong><span>{side.detail}</span></figcaption>
      <canvas ref={canvas} width={PICTURE.width} height={PICTURE.height} className={styles.picture} role="img" aria-label={`Video of ${side.name}`} />
      <video
        ref={(element) => { video.current = element; hold(element); }}
        src={clipUrl(side.clip.id, "working.mp4")}
        className={styles.source}
        crossOrigin="anonymous"
        muted
        playsInline
        preload="auto"
        aria-hidden="true"
        tabIndex={-1}
        onLoadedData={(event) => {
          setSize({ width: event.currentTarget.videoWidth, height: event.currentTarget.videoHeight });
          onReady();
        }}
        onError={onProblem}
      />
    </figure>
  );
}

function apart(row: Comparison): string {
  if (row.before === null || row.after === null) return "Only measured for one";
  if (row.verdict === "unclear" || row.verdict === "same") return "Too close to call";
  // From the rounded angles, so it always matches the two numbers beside it.
  if (row.name.endsWith("_deg")) return `${Math.abs(Math.round(row.after) - Math.round(row.before))}° apart`;
  return `${formatValue(row.name, Math.abs(row.after - row.before))} apart`;
}

function Differences({ pair, sameClip }: { pair: [SideRower, SideRower]; sameClip: boolean }) {
  // A crew timed together shares its drive time, so the two would always match.
  const shared = sameClip && pair.every((side) => side.rower.crew_timed);
  const rows = compareRowers(pair[0].rower, pair[1].rower)
    .filter((row) => SHOWN.includes(row.name) && !(shared && row.name === "drive_s") && (row.before !== null || row.after !== null))
    .sort((a, b) => SHOWN.indexOf(a.name) - SHOWN.indexOf(b.name));
  if (rows.length === 0) return null;
  return (
    <ul className={styles.differences} aria-label="What differs">
      {rows.map((row) => (
        <li key={row.name}>
          <strong style={{ color: PAIR_COLOURS[0] }}>{formatValue(row.name, row.before)}</strong>
          <span><small>{row.label}</small>{apart(row)}</span>
          <strong style={{ color: PAIR_COLOURS[1] }}>{formatValue(row.name, row.after)}</strong>
        </li>
      ))}
    </ul>
  );
}
