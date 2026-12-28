import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { howOften, inWords, missing } = await load("proposals/model.ts");
const row = (kind, evidence, text = "raw text") => ({ kind, text, evidence_json: JSON.stringify(evidence) });

test("each kind of proposal says what it is and what accepting it does", () => {
  const alias = inWords(row("alias", { token: "router", target: "pheasant-flock" }));
  assert.equal(alias.what, "“router” means “pheasant-flock”");
  assert.match(alias.effect, /also look for “pheasant-flock”/);
  assert.match(inWords(row("preference", { token: "deploy", prefix: "docs/ops/" })).effect, /rank documents in docs\/ops\/ higher/);
  assert.match(inWords(row("fact", { query: "refund policy" })).what, /Nothing here answers “refund policy”/);
});

test("a proposal with no readable basis falls back to its own text", () => {
  assert.equal(inWords(row("alias", {})).what, "raw text");
  assert.equal(inWords({ kind: "alias", text: "a -> b", evidence_json: "{broken" }).what, "a -> b");
  assert.equal(inWords({ kind: "fact", text: "a", evidence_json: null }).what, "a");
});

test("how often, and what is no longer kept", () => {
  assert.equal(howOften({ observations: 1, sessions: 1, last_seen: "2026-12-28T10:00:00Z" }), "Asked 1 time in 1 session, last on 2026-12-28");
  assert.equal(howOften({ observations: 4, sessions: 2, last_seen: "" }), "Asked 4 times in 2 sessions");
  assert.equal(missing(4, 4), null);
  assert.equal(missing(4, 0), "The questions behind this are no longer kept.");
  assert.equal(missing(4, 3), "1 more question is no longer kept.");
});
