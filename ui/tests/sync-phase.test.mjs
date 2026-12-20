import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { phaseLabel, queueCaption, sourceTask, laneCaption, stageSummary, unreadableFor, phaseSeconds } = await load("activity/syncPhase.ts");

const task = (over = {}) => ({
  task_id: "t1",
  source: "docs",
  mode: "incremental",
  state: "awaiting_claim",
  waiting_seconds: 12.4,
  attempts: 1,
  max_attempts: 5,
  position: 2,
  ...over,
});

test("known backend phases get names and unknown ones are passed through, never invented", () => {
  assert.equal(phaseLabel("listing"), "Scanning");
  assert.equal(phaseLabel("preparing"), "Parsing and chunking");
  assert.equal(phaseLabel("committing"), "Committing");
  assert.equal(phaseLabel("some_new_phase"), "some new phase");
  assert.equal(phaseLabel(""), null);
  assert.equal(phaseLabel(null), null);
});

test("a queue caption comes only from a listed task for that source", () => {
  const queue = { enabled: true, tasks: [task(), task({ task_id: "t2", source: "other" })] };
  assert.equal(sourceTask(queue, "docs").task_id, "t1");
  assert.equal(sourceTask(queue, "missing"), null);
  assert.equal(sourceTask({ enabled: false, tasks: [task()] }, "docs"), null);
  assert.equal(sourceTask(undefined, "docs"), null);
  assert.equal(queueCaption(task()), "awaiting an indexer · position 2 · 12s waiting");
  assert.equal(queueCaption(task({ state: "claimed", position: null, waiting_seconds: 0, attempts: 2 })), "claimed by an indexer · attempt 2 of 5");
  assert.equal(queueCaption(null), null);
});

test("lane names the partition and owner only when the monitor reports the source", () => {
  const monitor = { sources: [{ source: "docs", lane: { partition: 7, owner: "indexer-1" }, unreadable: { total: 1, items: [] } }] };
  assert.equal(laneCaption(monitor, "docs"), "partition 007 · owner indexer-1");
  assert.equal(laneCaption(monitor, "nope"), null);
  assert.equal(laneCaption(undefined, "docs"), null);
  assert.equal(unreadableFor(monitor, "docs").total, 1);
  assert.equal(unreadableFor(monitor, "nope"), null);
  const solo = { sources: [{ source: "docs", lane: { partition: 12, owner: null } }] };
  assert.equal(laneCaption(solo, "docs"), "partition 012");
});

test("stage summary lists only measured stages in the backend's order", () => {
  const timings = {
    stage_order: ["queue_ms", "prepare_ms", "total_ms"],
    sources: [
      {
        source: "docs",
        stages: {
          queue_ms: { label: "Queued", count: 3, p50: 400 },
          prepare_ms: { label: "Prepared", count: 0, p50: null },
          total_ms: { label: "Total", count: 3, p50: 2500 },
        },
      },
    ],
  };
  assert.deepEqual(stageSummary(timings, "docs"), [
    { key: "queue_ms", label: "Queued", p50: "400 ms" },
    { key: "total_ms", label: "Total", p50: "2.5 s" },
  ]);
  assert.deepEqual(stageSummary(timings, "other"), []);
  assert.deepEqual(stageSummary(undefined, "docs"), []);
});

test("time spent per phase skips what is under a second", () => {
  const rows = phaseSeconds({ phase_seconds: { listing: 0.2, preparing: 31 } });
  assert.deepEqual(rows, [{ phase: "preparing", label: "Parsing and chunking", seconds: 31 }]);
});
