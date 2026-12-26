import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { agentName, cardPill, duration, publicationPill, taskState, weekLine } = await load("admin/agentsModel.ts");

test("the week reads as tasks, p95 and refused", () => {
  assert.equal(weekLine({ tasks: 214, refused: 3, p95_ms: 4200 }), "214 tasks · p95 4.2 s · 3 refused");
  assert.equal(weekLine({ tasks: 1, refused: 0, p95_ms: 640 }), "1 task · p95 640 ms · 0 refused");
  assert.equal(weekLine(null), "No tasks in the last 7 days");
});

test("the publication pill says on, off or why not", () => {
  const state = { enabled: true, published: false, not_publishable: null };
  assert.equal(publicationPill({ ...state, published: true }).label, "On");
  assert.equal(publicationPill(state).label, "Off");
  assert.equal(publicationPill({ ...state, not_publishable: "It is private" }).label, "Cannot be published");
  assert.equal(publicationPill({ ...state, enabled: false }).label, "Off for this region");
});

test("a held card is never shown as checked", () => {
  assert.equal(cardPill({ agent: { status: "quarantined" } }).label, "Card held for review");
  assert.equal(cardPill({ agent: { status: "trusted" } }).label, "Card checked");
  assert.equal(cardPill({ agent: null }).label, "Card not read yet");
});

test("states, times and names read as words", () => {
  assert.equal(taskState("TASK_STATE_INPUT_REQUIRED"), "Input required");
  assert.equal(duration(null), "–");
  assert.equal(agentName("https://www.fleet-atlas.example.com/a"), "fleet-atlas");
  assert.equal(agentName("not a url"), "");
});
