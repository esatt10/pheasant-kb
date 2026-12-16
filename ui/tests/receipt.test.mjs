import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { passes, advance, received, stageLabel, latency } = await load("activity/receipt.ts");

const token = { source_id: "notes", seq: 41, token: "notes:41" };
const answer = (over = {}) => ({
  visible: true,
  token: { source_id: "notes", seq: 41, token: "notes:41" },
  watermark: { seq: 41, committed_at: "2026-12-15T10:00:00Z", lance_version: 7 },
  vectors: { lance_version: 7, ready: true },
  links: { catching_up: false, oldest_seconds: null },
  ...over,
});

test("a write is Received at once and Searchable only past the watermark", () => {
  const start = received("r1", "notes", "notes", token, 1000);
  assert.equal(stageLabel(start), "Received");
  const waiting = advance(start, answer({ visible: false, watermark: { seq: 40 } }), 2000);
  assert.equal(waiting.stage, "received");
  const done = advance(waiting, answer(), 5200);
  assert.equal(done.stage, "searchable");
  assert.equal(stageLabel(done), "Searchable now");
  assert.equal(latency(done), "4.2 s");
});

test("the server's visible flag alone never makes a receipt searchable", () => {
  const start = received("r1", "notes", "notes", token, 0);
  // Each of these says visible, and each fails to prove it.
  const lies = [
    answer({ watermark: { seq: 40 } }),
    answer({ watermark: null }),
    answer({ watermark: undefined }),
    answer({ token: { source_id: "notes", seq: 40, token: "notes:40" } }),
    answer({ token: { source_id: "other", seq: 41, token: "other:41" } }),
    answer({ token: null }),
    answer({ vectors: { ready: false } }),
    answer({ visible: "true" }),
  ];
  for (const lie of lies) {
    assert.equal(passes(lie, token), false, JSON.stringify(lie));
    assert.notEqual(advance(start, lie, 1).stage, "searchable", JSON.stringify(lie));
  }
});

test("a receipt with no token never becomes searchable", () => {
  const none = received("r2", "notes", "notes", { source_id: "notes", seq: null, token: null }, 0);
  assert.equal(none.token, null);
  assert.equal(advance(none, answer(), 1).stage, "received");
  assert.match(none.detail, /did not number/);
});

test("links still being drawn are said, and clear once caught up", () => {
  const start = received("r3", "notes", "notes", token, 0);
  const searchable = advance(start, answer({ links: { catching_up: true, oldest_seconds: 3 } }), 10);
  assert.equal(stageLabel(searchable), "Searchable now · links catching up");
  const settled = advance(searchable, answer(), 20);
  assert.equal(stageLabel(settled), "Searchable now");
  assert.equal(settled.searchableAt, 10);
});

test("a failed sync leaves the receipt unconfirmed, never searchable", () => {
  const start = received("r4", "notes", "notes", token, 0);
  const failed = advance(start, answer({ visible: false, watermark: { seq: 3 }, timed_out: true, sync: { status: "failed" } }), 5);
  assert.equal(failed.stage, "unconfirmed");
  assert.equal(stageLabel(failed), "Not searchable yet");
});

test("report receipts distinguish operations at one source position", () => {
  const report = { ...token, token: "notes:41!one" };
  const receipt = received("report", "Report", "notes", report, 0);
  assert.equal(advance(receipt, answer(), 1).stage, "received");
  assert.equal(advance(receipt, answer({ token: report }), 2).stage, "searchable");
  const update = (state) => answer({ token: report, visible: false, state });
  assert.equal(stageLabel(advance(receipt, update("removed"), 3)), "Removed");
  assert.equal(advance(receipt, update("failed"), 4).stage, "failed");
  assert.equal(advance(receipt, update("superseded"), 5).stage, "superseded");
  assert.equal(advance(receipt, { ...update("removed"), vectors: {ready:false} }, 6).stage, "received");
});
