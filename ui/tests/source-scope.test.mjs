import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const { scopeSentence, selectedSources, sourceCheck, toggledSource, withSources } = await load("state/sourceScope.ts");
const { syncView } = await load("browser/sourceSync.ts");
const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

const none = { sourceFilter: null, alsoSources: [], pathScope: null };

test("ticking sources builds a selection and unticking the last one asks everything again", () => {
  const two = toggledSource(toggledSource(none, "docs"), "wiki");
  assert.deepEqual(selectedSources(two), ["docs", "wiki"]);
  assert.deepEqual(selectedSources(toggledSource(two, "docs")), ["wiki"]);
  assert.deepEqual(toggledSource(toggledSource(two, "docs"), "wiki"), none);
});

test("a folder scope ticks its source partly, and ticking widens it to the whole source", () => {
  const folder = { sourceFilter: "docs", alsoSources: [], pathScope: { source: "docs", path: "guide", kind: "folder" } };
  assert.equal(sourceCheck(folder, "docs"), "partial");
  assert.equal(sourceCheck(folder, "wiki"), "off");
  assert.deepEqual(toggledSource(folder, "docs"), { sourceFilter: "docs", alsoSources: [], pathScope: null });
  assert.deepEqual(toggledSource(folder, "wiki"), { sourceFilter: "docs", alsoSources: ["wiki"], pathScope: null });
});

test("select all drops duplicates and any folder scope", () => {
  assert.deepEqual(withSources(["a", "b", "a"]), { sourceFilter: "a", alsoSources: ["b"], pathScope: null });
  assert.deepEqual(withSources([]), none);
});

test("the source level says what is asked", () => {
  assert.equal(scopeSentence(none, 3, null), "Asking every source.");
  assert.equal(scopeSentence(none, 3, "git_repository"), "Asking every git_repository source.");
  assert.equal(scopeSentence(withSources(["a", "b"]), 3, null), "Asking 2 of 3 sources.");
  assert.match(
    scopeSentence({ sourceFilter: "docs", alsoSources: [], pathScope: { source: "docs", path: "guide", kind: "folder" } }, 3, null),
    /^Asking only the folder docs\/guide\./,
  );
});

const item = (over) => ({ source: "docs", sources: [], active: true, state: "running", outcome: null, error: null, position: null,
  finished_at: null, progress: { fraction: null, current: null, total: null }, ...over });

test("a sync reads queued, running, done and failed from the activity list", () => {
  const facts = { source: "docs", items: [] };
  assert.equal(syncView(facts).state, "idle");
  assert.equal(syncView({ ...facts, receipt: { pending: true } }).state, "queued");
  const waiting = syncView({ ...facts, items: [item({ state: "waiting", position: 2 })] });
  assert.deepEqual([waiting.state, waiting.detail], ["queued", "position 2"]);
  const running = syncView({ ...facts, items: [item({ progress: { fraction: 0.5, current: 5, total: 10 } })] });
  assert.deepEqual([running.state, running.label, running.detail], ["running", "syncing 50%", "5 of 10"]);
  assert.equal(syncView({ ...facts, syncing: true }).state, "running");
  const done = item({ active: false, state: "done", outcome: "succeeded", finished_at: "2026-12-21T00:00:00Z" });
  assert.equal(syncView({ ...facts, receipt: { pending: false, item: done } }).state, "done");
  const missing = syncView({ ...facts, lastStatus: "path_missing", receipt: { pending: false, item: done } });
  assert.deepEqual([missing.state, missing.detail], ["failed", "path missing"]);
  const failed = syncView({ ...facts, receipt: { pending: false, item: { ...done, outcome: "failed", error: "no path" } } });
  assert.deepEqual([failed.state, failed.detail], ["failed", "no path"]);
  assert.equal(syncView({ ...facts, syncError: "no path" }).state, "failed");
  assert.equal(syncView({ ...facts, receipt: { pending: true, error: "lost" } }).state, "unconfirmed");
});

test("one source's part of a sync-all is its own progress, and other sources stay idle", () => {
  const all = item({ source: null, progress: { fraction: 0.1, current: 1, total: 10 },
    sources: [{ source: "docs", active: true, fraction: 0.75, current: 3, total: 4 }] });
  assert.equal(syncView({ source: "docs", items: [all] }).label, "syncing 75%");
  assert.equal(syncView({ source: "wiki", items: [all] }).state, "idle");
});

test("the sources rail is gone and its cards are the taxonomy's source level", () => {
  assert.equal(existsSync(new URL("../src/components/SourceRail.tsx", import.meta.url)), false);
  assert.ok(!/SourceRail|"sources"/.test(source("pages/Notebook.tsx")));
  assert.match(source("browser/SourceBrowser.tsx"), /<SourceLevel/);
  assert.match(source("browser/SourceCard.tsx"), /data-permission="sources\.manage"/);
});
