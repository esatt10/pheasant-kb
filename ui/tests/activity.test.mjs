import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { parseEvents, withRequested, badge, caption, stateLabel, exportsReady, transitions } = await load("activity/model.ts");

const base = {
  id: "t1", kind: "sync", label: "Sync docs", source: "docs", targets: ["docs"], state: "waiting", outcome: null,
  active: true, retry: false, lapsed: false, claimed_by: null, origin: "mcp", mode: "incremental", position: 2,
  waiting_seconds: 4, progress: { phase: null, current: null, total: null, fraction: null, detail: null,
  files_per_second: null, eta_seconds: null, seconds_since_progress: null }, sources: [], files: [], failed_files: 0,
  error: null, started_at: "2026-12-11T10:00:00Z", finished_at: null, job_id: null, task_id: "t1", request_id: null,
};
const item = (over) => ({ ...base, ...over });

test("events split across chunks are kept until complete", () => {
  const first = parseEvents("retry: 3000\n\nid: v1\nevent: snapshot\ndata: {\"a\":\ndata: 1}\n\nid: v2\ndata: {");
  assert.deepEqual(first.events, [{ id: "v1", event: "snapshot", data: "{\"a\":\n1}" }]);
  const second = parseEvents(`${first.rest}}\n\n: ping\n\n`);
  assert.deepEqual(second.events, [{ id: "v2", event: "message", data: "{}" }]);
  assert.equal(second.rest, "");
});

test("CRLF streams parse the same", () => {
  assert.equal(parseEvents("id: 1\r\ndata: x\r\n\r\n").events[0].data, "x");
});

test("a press shows at once as requested, then stands down for the server's item", () => {
  const at = Date.parse("2026-12-11T10:00:00Z");
  const pending = [{ id: "r1", label: "Sync docs", source: "docs", at }];
  const before = withRequested([], pending, at + 100);
  assert.equal(before.items[0].state, "requested");
  assert.equal(before.items[0].active, true);
  const after = withRequested([item({ started_at: "2026-12-11T10:00:01Z" })], before.pending, at + 1500);
  assert.equal(after.pending.length, 0);
  assert.deepEqual(after.items.map((entry) => entry.state), ["waiting"]);
  assert.equal(withRequested([], pending, at + 20000).pending.length, 0, "and gives up after its timeout");
});

test("the badge counts active work and warns on a stall", () => {
  assert.deepEqual(badge([]), { count: 0, tone: "none" });
  assert.deepEqual(badge([item({}), item({ id: "t2", state: "running" })]), { count: 2, tone: "busy" });
  assert.equal(badge([item({ state: "stalled" })]).tone, "warn");
  const failedNow = item({ active: false, state: "done", outcome: "failed", finished_at: new Date().toISOString() });
  assert.deepEqual(badge([failedNow]), { count: 0, tone: "error" });
});

test("captions say what is happening in words", () => {
  assert.match(caption(item({})), /Waiting for an indexer · position 2/);
  assert.match(caption(item({ retry: true, attempts: 2, max_attempts: 5, error: "timeout" })), /Waiting to retry \(attempt 2 of 5\) · timeout/);
  assert.match(caption(item({ state: "running", progress: { ...base.progress, phase: "indexing", current: 3, total: 10 } })), /indexing · 3 \/ 10/);
  assert.match(caption(item({ state: "done", active: false, outcome: "cancelled" })), /kept/);
  assert.equal(stateLabel(item({ state: "done", outcome: "partial" })), "partial");
  assert.equal(stateLabel(item({ retry: true })), "retrying");
});

test("finished exports this tab asked for are saved once", () => {
  const done = item({ kind: "export", state: "done", active: false, outcome: "succeeded", job_id: "j1",
    files: [{ part: 1, filename: "docs.zip", bytes: 10, documents: 2 }] });
  const taken = new Set();
  const want = (id) => (taken.has(id) ? false : (taken.add(id), true));
  assert.equal(exportsReady([done], want).length, 1);
  assert.equal(exportsReady([done], want).length, 0);
});

test("a state change refreshes pages, a progress tick does not", () => {
  const running = item({ state: "running" });
  assert.ok(!transitions([running], [{ ...running, progress: { ...running.progress, current: 5 } }]));
  assert.ok(transitions([running], [{ ...running, state: "done" }]));
  assert.ok(transitions([running], []));
});
