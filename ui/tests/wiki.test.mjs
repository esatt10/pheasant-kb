import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const { asideSays, estimateSays, logSays, markOf, money, roomFor, statusSays } = await load("wiki/wikiModel.ts");
const { measureRows } = await load("wiki/measures.ts");
const IDLE = { enabled: true, state: "idle", waiting: false, first_built_at: "2026-12-28", pages: 3, held: 0, progress: {} };

test("pages other topics replaced are counted", () => {
  assert.equal(asideSays(1), "1 page set aside");
  assert.equal(asideSays(147), "147 pages set aside");
  assert.match(statusSays({ ...IDLE, progress: { left: 2 } }), /2 more topics could have a page/);
});

test("the wiki says what it is doing in one sentence", () => {
  assert.equal(statusSays(IDLE), "Up to date.");
  assert.match(statusSays({ ...IDLE, enabled: false }), /Admin can turn it on/);
  assert.match(statusSays({ ...IDLE, state: "hidden" }), /off here/);
  assert.equal(statusSays({ ...IDLE, state: "running", progress: { done: 1, total: 4, now: "Harbor Ledger" } }), "Writing page 2 of 4: Harbor Ledger");
  assert.equal(statusSays({ ...IDLE, progress: { why: "Its limit is reached. The rest waits.", left: 12 } }), "Its limit is reached. The rest waits. 12 pages not written yet.");
  assert.match(statusSays({ ...IDLE, first_built_at: null, pages: 0 }), /after the next sync/);
});

test("a build says its pages and cost before anyone starts it", () => {
  assert.equal(estimateSays({ pages: 12, cost: 0.2 }), "12 pages to write, for about $0.20.");
  assert.equal(estimateSays({ pages: 1, cost: 0.002 }), "1 page to write, for under 1 cent.");
  assert.match(estimateSays({ pages: 3, cost: null }), /no stated price/);
  assert.match(estimateSays({ pages: 0, cost: 0 }), /already/);
  assert.equal(roomFor({ cost: 0.2 }), 0.3);
  assert.equal(money(0), "nothing");
});

test("a sentence that is not fully backed is marked, and a backed one is not", () => {
  assert.equal(markOf({ state: "backed" }), null);
  assert.equal(markOf({ state: "stale", note: "ledger-2.md changed." }).says, "ledger-2.md changed.");
  assert.equal(markOf({ state: "not_backed" }).label, "not backed");
  assert.equal(markOf({ state: "something new" }).label, "not checked");
});

test("the log names the document that caused a rewrite", () => {
  assert.equal(logSays({ did: "rewritten", sources: ["temp~scratch/ledger-2.md"] }), "Rewritten because ledger-2.md changed.");
  assert.equal(logSays({ did: "taken back" }), "The last change was taken back.");
});

test("the measures say a number and what to aim for", () => {
  const rows = Object.fromEntries(measureRows({ enabled: true, pages: 12, sentences: 200, backed_share: 0.9661, update_seconds_p95: 45, month_spent: 1.2, monthly_limit: 10 }).map((row) => [row.label, row.value]));
  assert.equal(rows["Sentences their documents back"], "96.6% of 200");
  assert.equal(rows["Page current after a sync"], "45 s");
  assert.equal(rows["This month, whole workspace"], "$1.20 of $10.00");
  assert.equal(measureRows({ enabled: true })[2].value, "No update yet");
});

test("EXT-1: an extension can add a section to a wiki page", () => {
  const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
  assert.match(read("extensions.tsx"), /wikiSections\?: readonly WikiSectionUi\[\]/);
  assert.match(read("wiki/PageView.tsx"), /one\.wikiSections \?\? \[\]/);
  assert.match(read("wiki/PageView.tsx"), /one\.applies\?\.\(page\) \?\? true/);
});
