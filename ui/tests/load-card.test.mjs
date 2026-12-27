import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { addressText, askable, barText, headline, loadItems, loadingLabel, range, receiptText, stageText, stillDismissed, waitText } = await load("activity/loadModel.ts");
const { trustChips } = await load("chat/trustModel.ts");

const ready = { state: "ready", percent: 100 };
const coverage = (over = {}) => ({ words: ready, meaning: ready, links: ready, ...over });
const behind = { state: "loading", percent: 41, left: 900, remaining_seconds: { low: 6, high: 33 }, slow: false };
const item = (over, wait = null) => ({ source: "docs", coverage: coverage(over), waiting_for: wait });

test("the first line says what can be asked now, in plain words", () => {
  const lines = [
    headline(item({ words: { state: "waiting", percent: 0 }, meaning: behind }, { reason: "other_load", source: "big", detail: "waiting for another load to finish" })),
    headline(item({ words: { state: "loading", percent: 20, documents: 1200, of: 6000 } })),
    headline(item({ meaning: behind })),
    headline(item({ meaning: { state: "paused", percent: 41 } })),
    headline(item({ links: { state: "loading", percent: null } })),
  ];
  assert.match(lines[1], /1,200 documents/);
  assert.match(lines[2], /by words now/);
  for (const line of lines) assert.doesNotMatch(line, /claimed|chunk|lane|embedding|partition/i);
});

test("time left is a range, then longer than usual", () => {
  assert.equal(stageText(behind), "41% · 6–33 s left");
  assert.equal(stageText({ ...behind, slow: true }), "41% · longer than usual");
  assert.equal(range({ low: 40, high: 300 }), "40 s – 5 min");
});

test("only unfinished sources are listed, once each", () => {
  const rows = [item({ meaning: behind }), item({ meaning: behind }), { ...item({}), source: "done" }, { source: null }];
  assert.deepEqual(loadItems(rows).map((row) => row.source), ["docs"]);
});

test("the chat has nothing to say once everything can be asked about", () => {
  assert.ok(askable(coverage({ links: { state: "loading", percent: null } })));
  assert.ok(askable(coverage({ meaning: { state: "off", percent: null } })));
  assert.ok(!askable(coverage({ meaning: behind })));
  assert.ok(!askable(coverage({ words: { state: "loading", percent: 20 } })));
});

test("a dismissed load stays dismissed until it finishes", () => {
  const held = ["docs"];
  assert.equal(stillDismissed(held, [item({ meaning: behind })]), held);
  assert.deepEqual(stillDismissed(held, []), []);
});

test("several loads are still one line in the chat", () => {
  assert.match(barText([item({ meaning: behind }), { ...item({ meaning: behind }), source: "b" }]), /^2 sources are still loading/);
  assert.match(barText([item({ meaning: behind })]), /by words now/);
});

test("a wait names what it is waiting for", () => {
  assert.equal(waitText({ reason: "other_load", source: "big", detail: "x" }), "Waiting for big to finish.");
});

test("an answer over a loading source says how far it is", () => {
  const loading = [item({ meaning: behind })];
  assert.equal(loadingLabel(loading), "Still loading: all by words, 41% by meaning");
  const answer = { mode: "llm", citations: [], counts: {} };
  assert.ok(trustChips({ ...answer, loading }, Date.now()).some((chip) => chip.key === "loading"));
  assert.ok(!trustChips(answer, Date.now()).some((chip) => chip.key === "loading"));
});

test("a checked address and a finished load are said in one line", () => {
  const estimate = { passages: 60, words_seconds: { low: 2, high: 11 }, meaning_seconds: { low: 2, high: 12 }, cost: { meaning: 0.0003 } };
  assert.equal(addressText({ readable: true, files: 10, estimate }), "10 files · by words in 2–11 s · by meaning in 2–12 s · under $0.01");
  const receipt = { documents: 10, passages: 60, left_out: 0, left_out_sample: [], words_seconds: 8, meaning_seconds: 14, cost_at_most: 0.001 };
  assert.equal(receiptText(receipt), "10 documents, 60 passages · words in 8 s · meaning in 14 s · at most $0.01 · nothing left out");
});
