import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { fromPart, isList, movedTo, pressesOf, pressNote, notesOf, markOf, progressSays, againSays, touchedIn, listSays } = await load("agent/listModel.ts");

const step = (n, more = {}) => ({
  n, do: "sync_source", title: `Step ${n}`, rows: [], warnings: [], confirm: `Do ${n}`, danger: false, level: 3,
  after: [], goes_on: false, press: "plain", pressed: false, state: "ready", can_undo: false, ...more,
});
const part = (steps, more = {}) => ({ list: "ls-1", list_title: "Three steps", list_state: "waiting", presses: steps.map((one) => one.n), steps, code: "c", ...more });

test("a card with steps is a list, a single action is not", () => {
  assert.ok(isList(part([step(1)])));
  assert.ok(!isList({ list: "ls-1" }));
  assert.ok(!isList({}));
  const list = fromPart(part([step(1), step(2)]));
  assert.deepEqual(fromPart(movedTo(list)), list);
});

test("one press covers what the server says it covers, and a delete keeps its own", () => {
  const steps = [step(1), step(2), step(3, { press: "second", level: 4 }), step(4, { press: "own", danger: true, level: 5 })];
  const list = fromPart(part(steps, { presses: [1, 2] }));
  const { main, label, apart } = pressesOf(list);
  assert.deepEqual(main, [1, 2]);
  assert.equal(label, "Do 2 steps");
  assert.deepEqual(apart.map((one) => one.n), [4]);
  assert.match(pressNote(list), /before step 3, because it reaches someone/);
  const last = fromPart(part([step(1, { state: "done" }), steps[3]], { presses: [4] }));
  assert.deepEqual(pressesOf(last).main, []);
  assert.deepEqual(pressesOf(last).apart.map((one) => one.n), [4]);
  const single = fromPart(part([step(1, { state: "done" }), step(2, { confirm: "Send it" })], { presses: [2] }));
  assert.equal(pressesOf(single).label, "Send it");
});

test("a step says what it waits for, what it costs and whether it can be undone", () => {
  assert.deepEqual(notesOf(step(3, { after: [1, 2], cost: "uses paid models", undo: "Undo" })), ["after 1 and 2", "uses paid models", "can be undone"]);
  assert.deepEqual(notesOf(step(3, { after: [1], goes_on: true, state: "done" })), []);
  assert.deepEqual([step(1), step(2, { state: "done" }), step(3, { state: "failed" }), step(4, { state: "unclear" })].map(markOf), ["1", "✓", "!", "?"]);
});

test("progress reads plainly at every moment", () => {
  const at = (state, steps) => fromPart(part(steps, { list_state: state }));
  assert.equal(progressSays(at("waiting", [step(1)])), "");
  assert.equal(progressSays(at("working", [step(1, { state: "done" }), step(2, { state: "following" }), step(3)])), "1 of 3 done, 1 under way");
  assert.equal(progressSays(at("ended", [step(1, { state: "done" }), step(2, { state: "failed" })])), "1 of 2 done, 1 did not work");
  assert.equal(progressSays(at("stopped", [step(1, { state: "done" }), step(2)])), "Stopped. 1 of 2 done");
  assert.equal(againSays(at("ended", [step(1, { state: "failed" }), step(2, { state: "failed" })])), "Try step 1 and 2 again");
  assert.equal(againSays(at("stopped", [step(1)])), "Go on");
});

test("only rows a step just changed are marked, once", () => {
  const touches = [{ kind: "source", id: "handbook" }];
  const before = fromPart(part([step(1, { state: "running", touches }), step(2, { state: "done", touches: [{ kind: "source", id: "old" }] })]));
  const now = fromPart(part([step(1, { state: "done", touches }), step(2, { state: "done", touches: [{ kind: "source", id: "old" }] })]));
  assert.deepEqual(touchedIn(before, now), touches);
  assert.deepEqual(touchedIn(now, now), []);
  assert.match(listSays(now), /^Three steps .*1\. Step 1: Done/);
});
