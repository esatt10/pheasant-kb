import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const tasks = await load("schedules/model.ts");
const watches = await load("watches/model.ts");

test("only words about timing are sent to be read as a task", () => {
  assert.ok(tasks.mightBeTask("Every Monday at 8, tell me what changed"));
  assert.ok(tasks.mightBeTask("remind me tomorrow"));
  assert.ok(!tasks.mightBeTask("What changed in the refund docs?"));
  assert.ok(!tasks.mightBeTask("@search every page"));
});

test("a task that waits for the person is shown first", () => {
  const task = { state: "active", ask_to_keep: false, post_waiting: null };
  assert.equal(tasks.groupOf(task), "active");
  assert.equal(tasks.groupOf({ ...task, ask_to_keep: true }), "needs");
  assert.equal(tasks.groupOf({ ...task, post_waiting: "pi-1" }), "needs");
  assert.equal(tasks.groupOf({ ...task, state: "proposed" }), "needs");
  assert.equal(tasks.groupOf({ ...task, state: "paused" }), "paused");
});

test("a run says whether it was late and that a quiet one used no model", () => {
  assert.equal(tasks.runSays({ state: "done", late: true, by_hand: false }), "New result (late)");
  assert.match(tasks.runSays({ state: "nothing_new", late: false, by_hand: false }), /No AI model/);
});

test("the button says what it does", () => {
  assert.equal(watches.doLabel({ edits: [{}, {}], destination: null }), "Use both changes");
  assert.equal(watches.doLabel({ edits: [], destination: { label: "#support" } }), "Post to #support");
});

test("pausing says what is still running", () => {
  assert.equal(watches.runningSays({ still_running: [] }), "Nothing is running.");
  assert.equal(watches.runningSays({ still_running: [{}] }), "1 job is still running.");
});
