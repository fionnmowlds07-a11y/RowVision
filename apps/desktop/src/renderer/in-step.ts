/** Lines two rowers up stroke by stroke, so both reach each catch and finish together. */

import type { Pose, Rower } from "@/lib/result";

export type Beat = { catch: number; finish: number; next: number };

/** One pair of strokes on the shared clock. Times are in seconds. */
export type Step = { beats: [Beat, Beat]; start: number; drive: number; recovery: number };

export type InStep = { steps: Step[]; total: number };

export type Moment = {
  step: number;
  /** Where each clip should be, in frames, with a fraction part way between two. */
  frames: [number, number];
  /** How fast each clip plays here. The slower rower plays at full speed. */
  rates: [number, number];
  part: "drive" | "recovery";
};

/** A rower's whole strokes, leaving out any they were not seen in or that were filmed end-on. */
export function beatsOf(rower: Pick<Rower, "strokes" | "left_out" | "unseen">): Beat[] {
  const skipped = new Set([...(rower.left_out ?? []), ...(rower.unseen ?? [])]);
  return rower.strokes.flatMap((stroke) => {
    const next = stroke.next_catch_frame;
    if (skipped.has(stroke.catch_frame) || typeof next !== "number") return [];
    if (stroke.finish_frame <= stroke.catch_frame || next <= stroke.finish_frame) return [];
    return [{ catch: stroke.catch_frame, finish: stroke.finish_frame, next }];
  });
}

/** Two rowers in one clip are paired on the same stroke. Two clips are paired first with first. */
export function pairBeats(first: Beat[], second: Beat[], sameClip: boolean): [Beat, Beat][] {
  if (!sameClip) return first.slice(0, second.length).map((beat, index) => [beat, second[index]]);
  return first.flatMap((beat): [Beat, Beat][] => {
    const near = second.reduce<Beat | null>((best, item) => (!best || Math.abs(item.catch - beat.catch) < Math.abs(best.catch - beat.catch) ? item : best), null);
    return near && Math.abs(near.catch - beat.catch) < (beat.next - beat.catch) / 2 ? [[beat, near]] : [];
  });
}

/** Each half of a stroke lasts as long as the slower rower takes over it. */
export function inStep(pairs: [Beat, Beat][], fps: [number, number]): InStep {
  let start = 0;
  const steps = pairs.map((beats) => {
    const longest = (length: (beat: Beat) => number) => Math.max(length(beats[0]) / fps[0], length(beats[1]) / fps[1]);
    const step = { beats, start, drive: longest((beat) => beat.finish - beat.catch), recovery: longest((beat) => beat.next - beat.finish) };
    start += step.drive + step.recovery;
    return step;
  });
  return { steps, total: start };
}

export function momentAt(line: InStep, seconds: number, fps: [number, number]): Moment | null {
  if (line.steps.length === 0) return null;
  const at = Math.min(Math.max(seconds, 0), line.total);
  let index = line.steps.length - 1;
  while (index > 0 && line.steps[index].start > at) index -= 1;
  const step = line.steps[index];
  const into = at - step.start;
  const driving = into < step.drive;
  const share = driving ? into / step.drive : Math.min((into - step.drive) / step.recovery, 1);
  const lasts = driving ? step.drive : step.recovery;
  const span = (beat: Beat) => (driving ? [beat.catch, beat.finish] : [beat.finish, beat.next]);
  const frame = (beat: Beat) => { const [from, to] = span(beat); return from + (to - from) * share; };
  const rate = (beat: Beat, side: 0 | 1) => { const [from, to] = span(beat); return (to - from) / fps[side] / lasts; };
  return {
    step: index,
    frames: [frame(step.beats[0]), frame(step.beats[1])],
    rates: [rate(step.beats[0], 0), rate(step.beats[1], 1)],
    part: driving ? "drive" : "recovery",
  };
}

/** The next catch on the shared clock after a time, or the last one before it. Null at either end. */
export function nextCatch(line: InStep, seconds: number, direction: 1 | -1): number | null {
  const catches = line.steps.map((step) => step.start);
  const found = direction > 0 ? catches.find((time) => time > seconds + 0.02) : catches.findLast((time) => time < seconds - 0.02);
  return found ?? null;
}

export type Crop = { x: number; y: number; width: number; height: number };

/** Trunk lengths across the picture, so both rowers are drawn the same size however they were filmed. */
const ACROSS = 5.2;
const ASPECT = 4 / 3;

/** The part of the picture to show on every frame: steady, on the rower, and never past the edges. */
export function followCrops(poses: Pose[], width: number, height: number, fps: number): Crop[] {
  const middle = (pose: Pose, a: number, b: number) => {
    const [first, second] = [pose?.[a], pose?.[b]];
    return first && second ? { x: (first[0] + second[0]) / 2, y: (first[1] + second[1]) / 2 } : null;
  };
  const trunks: number[] = [];
  const centres = poses.map((pose) => {
    const [shoulders, hips] = [middle(pose, 5, 6), middle(pose, 11, 12)];
    if (!shoulders || !hips) return null;
    trunks.push(Math.hypot(shoulders.x - hips.x, shoulders.y - hips.y));
    return { x: (shoulders.x + hips.x) / 2, y: (shoulders.y + hips.y) / 2 };
  });
  if (trunks.length === 0) return poses.map(() => ({ x: 0, y: 0, width, height }));
  const trunk = trunks.sort((a, b) => a - b)[Math.floor(trunks.length / 2)];
  const across = Math.min(width, height * ASPECT, trunk * ACROSS);
  const down = across / ASPECT;

  // Running sums, so the average over about a second is quick on a long clip.
  const reach = Math.max(Math.round(fps / 2), 1);
  const sums = [{ x: 0, y: 0, n: 0 }];
  for (const centre of centres) {
    const last = sums[sums.length - 1];
    sums.push(centre ? { x: last.x + centre.x, y: last.y + centre.y, n: last.n + 1 } : last);
  }
  let held: { x: number; y: number } | null = centres.find((centre) => centre !== null) ?? null;
  const within = (value: number, most: number) => Math.min(Math.max(value, 0), Math.max(most, 0));
  return centres.map((_, index) => {
    const from = sums[Math.max(index - reach, 0)];
    const to = sums[Math.min(index + reach + 1, centres.length)];
    const seen = to.n - from.n;
    // Where the rower is out of sight the picture stays where it last was.
    if (seen > 0) held = { x: (to.x - from.x) / seen, y: (to.y - from.y) / seen };
    return { x: within(held!.x - across / 2, width - across), y: within(held!.y - down / 2, height - down), width: across, height: down };
  });
}
