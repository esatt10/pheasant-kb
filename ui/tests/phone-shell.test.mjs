import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const { graphPhase } = await load("graph/graphPhase.ts");
const { sheetStop } = await load("shell/sheetStops.ts");
const { dismissedStill, longestWait, noticeKey, queuedSyncs } = await load("shell/queueNotice.ts");

test("a graph is empty only once an answer said so", () => {
  const nothing = { data: { nodes: [] }, isError: false };
  assert.equal(graphPhase({ data: undefined, isFetching: false, isError: false }), "loading");
  assert.equal(graphPhase({ ...nothing, isFetching: true }), "loading");
  assert.equal(graphPhase({ ...nothing, isFetching: false }), "empty");
  assert.equal(graphPhase({ data: undefined, isFetching: false, isError: true }), "failed");
  assert.equal(graphPhase({ data: { nodes: [1] }, isFetching: true, isError: false }), "ready");
});

test("a dragged sheet settles closed, half or full", () => {
  assert.deepEqual([0.1, 0.4, 0.9].map(sheetStop), ["closed", "half", "full"]);
});

const item = (id, more = {}) => ({
  id, kind: "sync", active: true, state: "waiting", retry: false, waiting_seconds: null, ...more,
});

test("only index tasks waiting for an indexer are queued syncs", () => {
  const items = [
    item("a"),
    item("b", { kind: "capture:browser_job" }),
    item("c", { state: "running" }),
    item("d", { retry: true }),
    item("e", { active: false }),
  ];
  assert.deepEqual(queuedSyncs(items).map((row) => row.id), ["a"]);
});

test("a wait nobody measured is not reported as 0s", () => {
  assert.equal(longestWait([item("a"), item("b", { waiting_seconds: 0 })]), null);
  assert.equal(longestWait([item("a", { waiting_seconds: 4 }), item("b", { waiting_seconds: 9 })]), 9);
});

test("a dismissed notice stays away until something new is queued", () => {
  const key = noticeKey([item("b"), item("a")]);
  assert.equal(dismissedStill(null, [item("a")]), false);
  assert.equal(dismissedStill(key, [item("a")]), true);
  assert.equal(dismissedStill(key, [item("a"), item("c")]), false);
});

test("the page declares its home-screen icon, manifest and safe-area viewport", () => {
  const read = (path) => readFileSync(new URL(`../${path}`, import.meta.url));
  const html = read("index.html").toString();
  assert.match(html, /viewport-fit=cover/);
  assert.match(html, /rel="apple-touch-icon" sizes="180x180" href="\/apple-touch-icon.png"/);
  assert.match(html, /rel="manifest" href="\/manifest.webmanifest"/);
  assert.match(html, /apple-mobile-web-app-title" content="pheasant"/);
  const size = (path) => {
    const bytes = read(path);
    return { width: bytes.readUInt32BE(16), height: bytes.readUInt32BE(20), color: bytes[25] };
  };
  const RGB = 2;
  assert.deepEqual(size("public/apple-touch-icon.png"), { width: 180, height: 180, color: RGB });
  const manifest = JSON.parse(read("public/manifest.webmanifest"));
  assert.deepEqual(manifest.icons.map((icon) => icon.purpose), ["any", "any", "maskable"]);
  for (const icon of manifest.icons) {
    const actual = size(`public${icon.src}`);
    assert.equal(`${actual.width}x${actual.height}`, icon.sizes);
    assert.equal(actual.color, RGB);
  }
});
