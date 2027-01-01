import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { ledgerRows, ledgerSays, stageSays, stagesOf, surfacesOf, timeSays, withLate } = await load("chat/speedModel.ts");
const { foundIn, settledWords } = await load("agent/aheadModel.ts");

const timings = {
  total_ms: 4000, named_ms: 3900, unnamed_ms: 100, unnamed_share: 0.025, first_passages_ms: 640, first_words_ms: 1500,
  stages: [
    { stage: "retrieve", start_ms: 0, ms: 600 },
    { stage: "search:graph", start_ms: 10, ms: 150, within: "retrieve", outcome: "cut_off" },
    { stage: "write", start_ms: 1000, ms: 2000, model: "gpt", model_calls: 1, cached_input_tokens: 9000, uncached_input_tokens: 1000 },
  ],
};

test("the ledger names each stage, its model and what was cached", () => {
  const rows = ledgerRows(timings);
  assert.deepEqual(rows.map((row) => row.says), ["Finding passages", "Search, graph", "Writing the answer"]);
  assert.equal(rows[1].cut, true);
  assert.equal(rows[1].inner, true);
  assert.equal(rows[2].tokens, "1,000 new, 9,000 cached");
  assert.equal(rows[2].share, 50);
  assert.equal(ledgerSays(timings), "4.00 s in all · passages after 640 ms · first words after 1.50 s");
});

test("times and stage names read in words", () => {
  assert.equal(timeSays(null), "—");
  assert.equal(timeSays(12_340), "12.3 s");
  assert.equal(stageSays("ext:gtm"), "Extension gtm");
  assert.equal(stageSays("some_new_stage"), "some new stage");
});

test("a late check joins the answer once it is told", () => {
  const answer = { answer: "Five days [1].", steps: [{ name: "answer" }], late: { answer: "r", status: "running", checks: ["conflicts"] } };
  const whole = withLate(answer, { answer: "r", status: "done", checks: ["conflicts"], conflicts: { pairs: [{ id: "x" }] }, steps: [{ name: "conflicts" }], note: "They disagree." });
  assert.equal(whole.late.status, "done");
  assert.equal(whole.conflicts.pairs.length, 1);
  assert.equal(whole.answer, "Five days [1].\n\nThey disagree.");
  assert.equal(whole.steps.length, 2);
  assert.equal(withLate(answer, { answer: "r", status: "interrupted", checks: [] }).answer, answer.answer);
});

test("Admin shows the whole first, then the slowest stages, with the web app first", () => {
  const one = (stage, surface, p50_ms) => ({ kind: "answer", stage, surface, p50_ms, p95_ms: p50_ms * 2, count: 3 });
  const report = { stages: [one("write", "ui", 900), one("retrieve", "mcp", 300), one("total", "ui", 4000), one("rewrite", "ui", 1200)] };
  assert.deepEqual(stagesOf(report, "answer").map((row) => row.stage), ["total", "rewrite", "write", "retrieve"]);
  assert.deepEqual(surfacesOf(report, "answer"), ["ui", "mcp"]);
  assert.deepEqual(stagesOf(report, "search"), []);
});

test("typing searches ahead only for words worth searching", () => {
  assert.equal(settledWords("how long"), "");
  assert.equal(settledWords("  how long   do refunds take "), "how long do refunds take");
  assert.equal(settledWords("@watch how long do refunds take"), "");
  assert.equal(settledWords("/pause the handbook source"), "");
  const found = foundIn([
    { title: "A", relative_path: "a.md", source_id: "s", chunks: [{ text_preview: "Five days" }] },
    { title: "A", relative_path: "a.md", source_id: "s" },
    { title: "B", relative_path: "b.md", source_id: "s" },
  ]);
  assert.equal(found.found, 3);
  assert.deepEqual(found.passages.map((one) => one.title), ["A", "B"]);
  assert.equal(found.passages[0].preview, "Five days");
});
