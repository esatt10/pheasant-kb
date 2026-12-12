import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { score, rank, step, opensBar } = await load("shell/commands.ts");

const commands = [
  { id: "a", label: "Activity", section: "Go to", keywords: ["jobs", "syncs"] },
  { id: "s", label: "Sources", section: "Go to" },
  { id: "d", label: "Sync docs", section: "Sources" },
  { id: "t", label: "Switch theme", section: "Actions", keywords: ["dark"] },
];

test("a whole-label prefix beats a word prefix beats letters in order", () => {
  assert.ok(score("Activity", "act") > score("Open activity", "act"));
  assert.ok(score("Open activity", "act") > score("Reactivate", "act"));
  assert.ok(score("Reactivate", "act") > score("a cat t", "act"));
  assert.equal(score("Sources", "xyz"), 0);
});

test("every part of the query has to match", () => {
  assert.deepEqual(rank(commands, "sy do").map((command) => command.id), ["d"]);
});

test("keywords find a command its label does not name", () => {
  assert.deepEqual(rank(commands, "jobs").map((command) => command.id), ["a"]);
  assert.deepEqual(rank(commands, "dark").map((command) => command.id), ["t"]);
});

test("an empty query keeps the given order", () => {
  assert.deepEqual(rank(commands, " ").map((command) => command.id), ["a", "s", "d", "t"]);
});

test("the arrows wrap at both ends", () => {
  assert.equal(step(0, 4, -1), 3);
  assert.equal(step(3, 4, 1), 0);
  assert.equal(step(1, 4, 1), 2);
  assert.equal(step(0, 0, 1), -1);
});

test("⌘K and Ctrl K open the bar, other chords do not", () => {
  const key = (over) => ({ key: "k", metaKey: false, ctrlKey: false, altKey: false, shiftKey: false, ...over });
  assert.ok(opensBar(key({ metaKey: true })));
  assert.ok(opensBar(key({ ctrlKey: true, key: "K" })));
  assert.ok(!opensBar(key({})));
  assert.ok(!opensBar(key({ ctrlKey: true, shiftKey: true })));
  assert.ok(!opensBar(key({ ctrlKey: true, key: "j" })));
});
