import { test } from "node:test";
import assert from "node:assert/strict";
import { load } from "./load.mjs";

const { filterBuilderQuestions } = await load("pages/builderQuestionFilter.ts");
const rows = [
  { question: "Who owns the release?", minimal_answer: "The platform team." },
  { question: "When is the freeze?", minimal_answer: "Friday." },
];

test("question filter searches question and answer text without changing scope", () => {
  assert.deepEqual(filterBuilderQuestions(rows, "PLATFORM"), [rows[0]]);
  assert.deepEqual(filterBuilderQuestions(rows, "freeze"), [rows[1]]);
});

test("empty question filter preserves every starter", () => {
  assert.deepEqual(filterBuilderQuestions(rows, "  "), rows);
});
