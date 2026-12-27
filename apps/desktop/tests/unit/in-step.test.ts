import { expect, test } from "vitest";
import type { Pose } from "@/lib/result";
import { beatsOf, followCrops, inStep, momentAt, nextCatch, pairBeats } from "../../src/renderer/in-step";

const stroke = (at: number, drive = 12, recovery = 18) => ({ catch_frame: at, finish_frame: at + drive, next_catch_frame: at + drive + recovery });
const beat = (at: number, drive = 12, recovery = 18) => ({ catch: at, finish: at + drive, next: at + drive + recovery });

test("only whole strokes the rower was seen in are used", () => {
  const strokes = [stroke(0), stroke(30), stroke(60), { ...stroke(90), next_catch_frame: null }, { ...stroke(120), finish_frame: 120 }];
  expect(beatsOf({ strokes, left_out: [30], unseen: [60] })).toEqual([beat(0)]);
});

test("rowers in one clip are paired on the same stroke, even when one missed some", () => {
  const pairs = pairBeats([beat(0), beat(30), beat(60)], [beat(32), beat(61)], true);
  expect(pairs.map(([a, b]) => [a.catch, b.catch])).toEqual([[30, 32], [60, 61]]);
  expect(pairBeats([beat(0)], [], true)).toEqual([]);
});

test("two clips are paired first with first, as far as the shorter goes", () => {
  const pairs = pairBeats([beat(5), beat(35)], [beat(100), beat(130), beat(160)], false);
  expect(pairs.map(([a, b]) => [a.catch, b.catch])).toEqual([[5, 100], [35, 130]]);
});

test("both rowers are at the catch and the finish together, at different rates and frame rates", () => {
  // One second drive and two second recovery, against half a second and one.
  const fps: [number, number] = [30, 60];
  const line = inStep([[beat(0, 30, 60), beat(600, 30, 60)], [beat(90, 30, 60), beat(690, 30, 60)]], fps);
  expect(line.total).toBeCloseTo(6);
  expect(momentAt(line, 0, fps)).toMatchObject({ step: 0, frames: [0, 600], part: "drive", rates: [1, 0.5] });
  expect(momentAt(line, 1, fps)).toMatchObject({ frames: [30, 630], part: "recovery" });
  expect(momentAt(line, 2, fps)!.frames).toEqual([60, 660]);
  expect(momentAt(line, 3, fps)).toMatchObject({ step: 1, frames: [90, 690] });
  expect(momentAt(line, 99, fps)!.frames).toEqual([180, 780]);
  expect(momentAt(line, -1, fps)!.frames).toEqual([0, 600]);
  expect(momentAt(inStep([], fps), 0, fps)).toBeNull();
});

test("the same stroke of one clip plays at its real speed", () => {
  const line = inStep([[beat(0), beat(0)]], [30, 30]);
  expect(momentAt(line, 0.2, [30, 30])).toMatchObject({ rates: [1, 1] });
  expect(momentAt(line, 0.2, [30, 30])!.frames[0]).toBeCloseTo(6);
});

test("jumping between catches stops at either end", () => {
  const line = inStep([[beat(0), beat(0)], [beat(30), beat(30)]], [30, 30]);
  expect(nextCatch(line, 0, 1)).toBeCloseTo(1);
  expect(nextCatch(line, 1, 1)).toBeNull();
  expect(nextCatch(line, 1.4, -1)).toBeCloseTo(1);
  expect(nextCatch(line, 0, -1)).toBeNull();
});

function pose(x: number, trunk = 50): Pose {
  return Array.from({ length: 17 }, (_, joint) => [x, joint < 11 ? 200 : 200 + trunk, 0.9]);
}

test("the crop follows the rower steadily and shows both at one size", () => {
  const poses = Array.from({ length: 60 }, (_, n) => pose(400 + n * 2 + (n % 2 ? 6 : -6)));
  const crops = followCrops(poses, 1280, 720, 30);
  expect(crops[30].width).toBeCloseTo(260);
  expect(crops[30].width / crops[30].height).toBeCloseTo(4 / 3);
  // The rower jitters 12 pixels a frame and drifts 2. The crop only drifts.
  expect(Math.abs(crops[31].x - crops[30].x)).toBeLessThan(3);
  expect(crops[30].x + crops[30].width / 2).toBeCloseTo(460, -1);
});

test("the crop holds still where the rower is lost, and stays in the picture", () => {
  const poses: Pose[] = [...Array.from({ length: 5 }, () => pose(10)), ...Array.from({ length: 60 }, () => null)];
  const crops = followCrops(poses, 1280, 720, 30);
  expect(crops[0].x).toBe(0);
  expect(crops[64]).toEqual(crops[20]);
  expect(followCrops([null], 1280, 720, 30)).toEqual([{ x: 0, y: 0, width: 1280, height: 720 }]);
});
