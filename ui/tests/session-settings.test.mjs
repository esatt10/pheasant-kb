import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const model = await load("session/settingsModel.ts");
const records = await load("session/recordsModel.ts");
const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

const row = (name, value, origin = "built_in", more = {}) => ({ name, label: name, says: "", choices: ["auto", "x"], lockable: true, value, origin, locked: origin === "lock", ...more });
const held = (...rows) => ({ settings: rows, session: {}, changed: [], who_can_change: "" });

test("SET-1 Ask and Agent draw one panel, and what only Ask has is listed with a reason", () => {
  for (const page of ["chat/ChatPanel.tsx", "agent/AgentSession.tsx"]) {
    assert.match(source(page), /<SessionPanel/);
    assert.match(source(page), /<SaveThread/);
    assert.match(source(page), /requestOf\(held\)/);
    assert.match(source(page), /<KeywordReference/);
  }
  assert.ok(Object.values(model.ONLY_IN_ASK).every((why) => why.length > 20));
});

test("SET-1 every setting the server knows reaches the question", () => {
  const server = readFileSync(new URL("../../src/pheasant/services/session_settings.py", import.meta.url), "utf8");
  const named = [...server.matchAll(/Setting\(\s*"(\w+)"/g)].map((one) => one[1]);
  const only = [...server.match(/FOR_THIS_SESSION = \{([\s\S]*?)\n\}/)[1].matchAll(/^\s+"(\w+)":/gm)].map((one) => one[1]);
  assert.ok(named.length >= 9 && only.length === 6);
  const drawn = ["session/SessionRows.tsx", "session/SessionPanel.tsx", "session/settingsModel.ts"].map(source).join("\n");
  for (const name of [...named, ...only]) assert.ok(drawn.includes(`"${name}"`) || drawn.includes(`${name}:`), name);
});

test("SET-2 a change shows at once, and a reset goes back to where it came from", () => {
  const first = held(row("length", "long", "workspace"), row("web", "auto", "knowledge_base"));
  const next = model.applied(first, { length: "short", as_of: "2026-04-01", sources: ["docs"] });
  assert.equal(model.own(next, "length"), "short");
  assert.deepEqual(next.changed, ["as_of", "length", "sources"]);
  assert.deepEqual(
    { ...model.requestOf(next) },
    { depth: "short", web: null, artifacts: null, live: null, workflow: null, decision_model: null, as_of: "2026-04-01", source_names: ["docs"], source_types: null, exclude_documents: null, path_prefix: null, knowledge_bases: null },
  );
  assert.equal(model.rowOf(model.applied(next, { length: null }, first), "length").origin, "workspace");
  assert.deepEqual(model.applied(next, { sources: [] }).session, { as_of: "2026-04-01" });
});

test("SET-3 a locked setting does not move on the page", () => {
  const locked = held(row("web", "off", "lock"));
  assert.equal(model.applied(locked, { web: "on" }).settings[0].value, "off");
  assert.equal(model.requestOf(locked).web, null);
  assert.equal(model.webOf(locked), "off");
});

test("auto said in a session means the web may be used when sources fall short", () => {
  assert.equal(model.webOf(held(row("web", "off", "knowledge_base"))), "default");
  assert.equal(model.requestOf(held(row("web", "auto", "session"))).web, "fallback");
  assert.equal(model.webOf(held(row("web", "on", "session"))), "always");
  assert.deepEqual(model.requestOf(held(row("reasoning", "high", "session"))).options, { reasoning_effort: "high" });
});

test("a step says in words what happened to each address", () => {
  const added = ["searchable", "searchable", "reading", "unreadable"].map((state) => ({ state }));
  assert.equal(records.addedSays(added), "2 searchable, 1 being read, 1 could not be read");
  assert.equal(records.approvalSays({ approval: { by: "dana", how: "pressed", channel: "ui" } }), "Approved by dana (pressed, ui)");
  assert.equal(records.approvalSays({ approval: null }), null);
  assert.equal(records.costSays(0.002), "under $0.01");
});
