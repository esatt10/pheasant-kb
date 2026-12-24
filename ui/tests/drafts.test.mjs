import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const model = await load("drafts/model.ts");
const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const css = read("drafts/draft.css");
const pane = read("drafts/DraftPane.tsx");

const support = { total: 10, cited: 6, backed: 5, partly: 1, not_backed: 0, no_citation: 2, added: 2, stale: 0, unchecked: 0 };
const sentence = (over = {}) => ({ id: "s1", text: "It restarts at 03:00.", origin: "source", state: "backed", citations: [1], ...over });
const source = { index: 1, source: "notes", path: "a.md", text: "The daemon restarts nightly at 03:00 UTC.", status: "current", availability: "captured" };

test("the meter keeps added sentences as their own part and says so in words", () => {
  const parts = model.meterParts(support);
  assert.deepEqual(parts.map((p) => [p.key, p.count]), [["backed", 5], ["weak", 1], ["own", 2], ["added", 2]]);
  assert.equal(parts.reduce((sum, part) => sum + part.percent, 0), 100);
  assert.equal(model.meterText(support), "5 of 10 sentences backed, 1 to fix, 2 your own, 2 added, not cited");
  assert.equal(model.meterText({ ...support, total: 0 }), "Nothing written yet");
});

test("the matched words of a passage are marked, and overlapping spans are not repeated", () => {
  const claims = [
    { claim: "a", verdict: "supported", passage: 1, span: [4, 26], quote: "daemon restarts nightly" },
    { claim: "b", verdict: "supported", passage: 1, span: [11, 40] },
    { claim: "c", verdict: "supported", passage: 2, span: [0, 3] },
    { claim: "d", verdict: "supported", passage: 1, span: [0, 999] },
  ];
  const checked = sentence({ check: { state: "backed", claims } });
  const parts = model.passageParts(source, checked);
  assert.equal(parts.map((p) => p.text).join(""), source.text);
  assert.deepEqual(parts.map((p) => p.match), [false, true, true, false]);
  assert.equal(model.passageTarget({ ...source, chunk_id: "c1" }, checked).passage, "daemon restarts nightly");
  assert.equal(model.passageTarget({ ...source, chunk_id: "c1" }, checked).chunkId, undefined);
  assert.deepEqual(model.passageTarget({ ...source, chunk_id: "c1" }, sentence()), { chunkId: "c1", passage: source.text });
});

test("the fixes offered fit the sentence", () => {
  const names = (over) => model.fixesFor(sentence(over)).map((f) => f.action);
  assert.deepEqual(names(), ["mine", "edit", "remove"]);
  assert.deepEqual(names({ state: "partly" }), ["trim", "find_support", "mine", "edit", "remove"]);
  assert.deepEqual(names({ state: "added", origin: "added", citations: [] }), ["find_support", "mine", "edit", "remove"]);
  assert.deepEqual(names({ state: "no_citation", origin: "person", citations: [] }), ["find_support", "edit", "remove"]);
  assert.equal(model.fixesFor(sentence({ state: "added", origin: "added" })).find((f) => f.action === "mine").label, "Keep as mine");
});

test("skipped questions send nothing, and own words are sent as typed", () => {
  const questions = [{ id: "reader" }, { id: "scope" }, { id: "latitude" }];
  const picked = { reader: model.OWN_WORDS, scope: model.YOU_CHOOSE, latitude: "creative" };
  assert.deepEqual(model.answersToSend(questions, picked, { reader: " the board " }), { reader: "the board", latitude: "creative" });
  assert.deepEqual(model.answersToSend(questions, { reader: model.OWN_WORDS }, { reader: "  " }), {});
});

test("a brief entry is read whether it is bare or says who set it", () => {
  const draft = { brief: { intent: "decide", latitude: { value: "creative", by: "request" } } };
  assert.equal(model.briefValue(draft, "intent"), "decide");
  assert.equal(model.briefValue(draft, "latitude"), "creative");
  assert.equal(model.briefValue(draft, "tone"), "");
});

test("only the parts of the brief that were changed are sent", () => {
  const draft = { assumptions: [{ id: "reader", value: "Leads" }, { id: "tone", value: "Plain" }] };
  assert.deepEqual(model.changedBrief(draft, { reader: " The board ", tone: "Plain" }), { reader: "The board" });
  assert.deepEqual(model.changedBrief(draft, { reader: " " }), {});
});

test("sections move within the outline and a change is noticed", () => {
  const sections = [{ id: "a", title: "One" }, { id: "b", title: "Two" }];
  assert.deepEqual(model.moved(["a", "b", "c"], 1, -1), ["b", "a", "c"]);
  assert.deepEqual(model.moved(["a", "b"], 0, -1), ["a", "b"]);
  assert.equal(model.outlineChanged(sections, sections.map((s) => ({ ...s }))), false);
  assert.equal(model.outlineChanged(sections, model.moved(sections, 0, 1)), true);
  assert.equal(model.outlineChanged(sections, [...sections, { title: "Three" }]), true);
});

test("a draft keeps to the sources chosen for the chat", () => {
  const none = { sourceFilter: null, alsoSources: [], pathScope: null };
  assert.deepEqual(model.draftScope(none), {});
  assert.deepEqual(model.draftScope({ ...none, sourceFilter: "a", alsoSources: ["b"] }), { source_names: ["a", "b"] });
  assert.deepEqual(model.draftScope({ ...none, sourceFilter: "a", pathScope: { source: "a", path: "x/y" } }), { source_names: ["a"], path_prefix: "x/y" });
});

test("only a long answer is offered as a draft", () => {
  assert.equal(model.isLongAnswer({ answer: "Short." }), false);
  assert.equal(model.isLongAnswer({ answer: "Short.", route: { depth: "long" } }), true);
  assert.equal(model.isLongAnswer({ answer: "## a\nx\n## b\nx\n## c\nx" }), true);
});

test("every state but your own words has its own underline, and added carries words", () => {
  const styles = [...css.matchAll(/data-state="(\w+)"\] \.draft-sentence__text,?[^}]*?text-decoration-style: (\w+)/g)].map((m) => m[2]);
  assert.deepEqual([...new Set(styles)].sort(), ["dashed", "dotted", "double", "solid", "wavy"]);
  assert.equal(model.STATE_LABELS.added, "Added, not cited");
  assert.match(read("drafts/DraftSentences.tsx"), /draft-added/);
  assert.equal(new Set(Object.values(model.STATE_LABELS)).size, 7);
});

test("the drafting styles use tokens only and keep text at 12px or more", () => {
  assert.doesNotMatch(css, /#[0-9a-f]{3,8}\b|rgba?\(/i);
  for (const [, size] of css.matchAll(/font-size: ([^;]+);/g)) assert.match(size, /^max\(1[2-9]px, /);
  for (const [, radius] of css.matchAll(/border-radius: ([^;]+);/g)) assert.match(radius, /^var\(--radius/);
});

test("all six formats and the zip are offered, in the pane and in Artifacts", () => {
  assert.deepEqual(model.EXPORTS.map((e) => e.format).sort(), ["docx", "html", "json", "md", "pdf", "pptx", "zip"]);
  assert.match(pane, /EXPORTS\.map/);
  assert.match(read("artifacts/ArtifactsPanel.tsx"), /EXPORTS\.map/);
});

test("writes are gated by the artifact permission", () => {
  for (const file of readdirSync(new URL("../src/drafts", import.meta.url)).filter((name) => name.endsWith(".tsx") && name !== "DraftSentences.tsx")) {
    assert.match(read(`drafts/${file}`), /data-permission="artifacts\.manage"/, file);
  }
});

test("a draft opens beside the chat, is remembered, and goes with its knowledge base", () => {
  const session = read("state/session.tsx");
  assert.match(session, /inner: \["draft"\]/);
  assert.match(session, /"draftId",/);
  assert.match(session, /case "switch-knowledge-base":[\s\S]*?draftId: null/);
  assert.match(read("pages/Notebook.tsx"), /mobileTab === "draft" && state\.draftId/);
  assert.match(read("extensions.tsx"), /draftActions\?: readonly DraftActionUi\[\]/);
});
