import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const model = await load("findings/model.ts");

test("a finding names its agent, person, session and how often it was left", () => {
  const one = { agent: "codex", session: "0123456789abcdef", written_by: "ana", times_left: 1 };
  assert.equal(model.whoLeft(one), "codex for ana, session 0123456789ab");
  assert.equal(model.whoLeft({ ...one, times_left: 3, session: null }), "codex for ana, left 3 times");
  assert.equal(model.whoLeft({ agent: null, session: null, written_by: null, times_left: 1 }), "An agent");
});

test("a kind is said in words, and one that moves ranking says so", () => {
  assert.equal(model.kindLabel("dead_end"), "Dead end");
  assert.match(model.kindLabel("alias"), /ranking/);
  assert.equal(model.kindLabel("new_sort"), "New sort");
});

test("a job says what is done and why it ended", () => {
  assert.equal(model.jobProgress({ parts: 5, done: 2, closed_at: null, closed_reason: null }), "2 of 5 parts done");
  assert.equal(model.jobProgress({ parts: 5, done: 5, closed_at: "x", closed_reason: "finished" }), "5 of 5 parts done, ended: finished");
  assert.equal(model.jobProgress({ parts: 0, done: 0, closed_at: null, closed_reason: null }), "No parts");
});

test("the page offers exactly the steps the server allows", () => {
  const python = readFileSync(new URL("../../src/pheasant/services/findings.py", import.meta.url), "utf8");
  const names = Object.fromEntries([...python.matchAll(/^    "([a-z_]+)",$/gm)].map((m) => [m[1].toUpperCase().replace("NEEDS_A_LOOK", "NEEDS_LOOK"), m[1]]));
  const allowed = (move) => python.match(new RegExp(`"${move}": \\(\\(([^)]*)\\)`))[1].split(",").map((n) => names[n.trim()]).filter(Boolean).sort();
  const offered = (rule) => model.STATES.map((s) => s.value).filter(rule).sort();
  assert.deepEqual(offered(model.canConfirm), allowed("confirm"));
  assert.deepEqual(offered(model.canReject), allowed("reject"));
});
