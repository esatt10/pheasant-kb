import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { early, framesOf } = await load("agent/earlyModel.ts");

test("steps are read as they arrive, and a half event waits for its end", () => {
  const first = framesOf('data: {"type":"step","says":"One"}\n\ndata: {"type":"st');
  assert.deepEqual(first.events, [{ type: "step", says: "One" }]);
  const second = framesOf(`${first.rest}ep","says":"Two"}\n\n`);
  assert.deepEqual(second.events, [{ type: "step", says: "Two" }]);
  assert.equal(second.rest, "");
});

test("steps show early only after a reply says that an Admin switched it on", () => {
  assert.equal(early.on, false);
  early.seen({ parts: [], early: true });
  assert.equal(early.on, true);
  early.seen({ parts: [] });
  assert.equal(early.on, false);
});
