import test from "node:test";
import assert from "node:assert/strict";
import { createWatchRanges, newSessionId } from "./watchRanges.js";

const play = (w, from, to, rate = 1) => {
  for (let t = from; t <= to; t += 0.25 * rate) w.tick(t, rate);
};

test("a skipped part is not counted", () => {
  const w = createWatchRanges();
  play(w, 0, 10);
  w.close(); // the `seeking` event
  play(w, 590, 600);
  assert.deepEqual(w.take(), [[0, 10], [590, 600]]);
});

test("taking a report keeps playing from the same point, at double speed too", () => {
  const w = createWatchRanges();
  play(w, 0, 5, 2);
  assert.deepEqual(w.take(), [[0, 5]]);
  play(w, 5, 10, 2);
  assert.deepEqual(w.take(), [[5, 10]]);
});

test("a failed report is sent again", () => {
  const w = createWatchRanges();
  play(w, 0, 3);
  const sent = w.take();
  w.putBack(sent);
  assert.deepEqual(w.take(), [[0, 3]]);
});

test("session ids are UUIDs", () => {
  assert.match(newSessionId(), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}$/);
});
