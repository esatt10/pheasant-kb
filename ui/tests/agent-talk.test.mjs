import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { historyOf, shownItems, changesState, settled, settledSays } = await load("agent/talkModel.ts");
const turn = (id, said, more = {}) => ({ id, said, parts: [], pending: false, ...more });

test("only answered questions are remembered, the newest six", () => {
  const turns = [turn("0", null), turn("1", "What's ready?"), ...Array.from({ length: 8 }, (_, n) => turn(`q${n}`, `q${n}`, { answer: { answer: `a${n}` } }))];
  const held = historyOf(turns);
  assert.deepEqual(held.map((one) => one.question), ["q2", "q3", "q4", "q5", "q6", "q7"]);
  assert.equal(held[0].answer, "a2");
});

test("an item already in the conversation is not announced again", () => {
  const turns = [turn("1", "ready", { parts: [{ type: "text", text: "", tone: "plain" }, { type: "item", item: { id: "p1" } }] })];
  assert.deepEqual([...shownItems(turns)], ["p1"]);
});

test("only words that change something refresh the other pages", () => {
  assert.ok(changesState("pause") && changesState("use"));
  assert.ok(!changesState("ready") && !changesState("question"));
});

test("a card that was acted on is replaced by its outcome and the rest stays", () => {
  const card = { type: "item", item: { id: "p1", title: "Fix" } };
  const before = turn("1", "ready", { parts: [{ type: "text", text: "One" }, card, { type: "link", label: "All" }] });
  const after = settled(before, 1, [{ type: "text", text: settledSays("Fix", "use") }]);
  assert.deepEqual(after.map((part) => part.text ?? part.label), ["One", "Done: Fix", "All"]);
  assert.equal(shownItems([{ ...before, parts: after }]).size, 0);
});
