import { test } from "node:test";
import assert from "node:assert/strict";
import { load } from "./load.mjs";

const { focusFromPassage } = await load("browser/passageFocus.ts");

const page = [
  "PostgreSQL",
  "News",
  "PostgreSQL 18.2, 17.8, 16.12 Released!",
  "The PostgreSQL Global Development Group has released",
  "an update to all supported versions.",
  "Events",
].join("\n");

test("a one-line snippet finds a passage the page splits across lines", () => {
  const focus = focusFromPassage(
    page,
    "PostgreSQL 18.2, 17.8, 16.12 Released! The PostgreSQL Global Development Group has released an update",
  );
  assert.equal(focus.start_line, 3);
  assert.equal(focus.end_line, 5);
});

test("a snippet cut mid-word at either end still lands on its lines", () => {
  const focus = focusFromPassage(page, "…lobal Development Group has released an update to all supp…");
  assert.equal(focus.start_line, 4);
  assert.equal(focus.end_line, 5);
});

test("a snippet the page does not hold gives no line range", () => {
  const focus = focusFromPassage(page, "Nothing on this page reads like this sentence at all");
  assert.equal(focus.start_line, null);
  assert.equal(focus.excerpt, "Nothing on this page reads like this sentence at all");
});

test("no snippet is no focus", () => {
  assert.equal(focusFromPassage(page, "  "), null);
});

test("a snippet whose wording drifts from the page is placed by the part that matches", () => {
  const focus = focusFromPassage(
    page,
    "The PostgreSQL Global Development Group has released an update to every version it still maintains",
  );
  assert.equal(focus.start_line, 4);
});
