import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const ROOT = fileURLToPath(new URL("../..", import.meta.url));
const EXTENSION = join(ROOT, "extensions", "capture", "ui");

async function model() {
  const source = readFileSync(join(EXTENSION, "model.ts"), "utf8");
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2021 } }).outputText;
  return import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);
}

const read = (name) => readFileSync(join(EXTENSION, name), "utf8");

test("a trail reason names the preset that left a page out, and a removal", async () => {
  const { reasonText } = await model();
  assert.equal(reasonText("preset:banking"), "Left out by the Banking rule");
  assert.equal(reasonText("preset:made_up"), "Left out by the made up rule");
  assert.equal(reasonText("removed"), "You marked this as not work");
  assert.equal(reasonText("below_threshold"), "below threshold");
  assert.equal(reasonText(""), "");
});

test("a decision reads as what happened to the page", async () => {
  const { decisionText } = await model();
  assert.equal(decisionText({ decision: "kept", capture_id: "c1" }), "Captured");
  assert.equal(decisionText({ decision: "kept", capture_id: null }), "Uploaded");
  assert.equal(decisionText({ decision: "noise", capture_id: null }), "Not work");
  assert.equal(decisionText({ decision: "candidate", capture_id: null }), "Waiting for a decision");
  assert.equal(decisionText({ decision: "other", capture_id: null }), "Seen");
});

test("an event offers Remove only for a capture, and Not work only once", async () => {
  const { eventActions } = await model();
  assert.deepEqual(eventActions({ decision: "kept", capture_id: "c1", uploaded: true }), { remove: true, makePrivate: true, notWork: true });
  assert.deepEqual(eventActions({ decision: "noise", capture_id: null, uploaded: false }), { remove: false, makePrivate: false, notWork: false });
  assert.deepEqual(eventActions({ decision: "candidate", capture_id: null, uploaded: false }), { remove: false, makePrivate: false, notWork: true });
});

test("Never this site adds one host, once, sorted", async () => {
  const { withEntry, withoutEntry } = await model();
  assert.deepEqual(withEntry(["b.test", "a.test"], "a.test"), ["a.test", "b.test"]);
  assert.deepEqual(withEntry([], "*.bank"), ["*.bank"]);
  assert.deepEqual(withoutEntry(["a.test", "b.test"], "a.test"), ["b.test"]);
});

test("a preset switch adds or removes one preset", async () => {
  const { withPreset } = await model();
  assert.deepEqual(withPreset(["banking"], "health", true).sort(), ["banking", "health"]);
  assert.deepEqual(withPreset(["banking", "health"], "banking", false), ["health"]);
});

test("a host is normalised, and rejected when it is not a host", async () => {
  const { normalizeHost } = await model();
  assert.equal(normalizeHost("https://Example.test/path?x=1"), "example.test");
  assert.equal(normalizeHost("*.bank"), "*.bank");
  assert.equal(normalizeHost("bad host!"), null);
  assert.equal(normalizeHost("   "), null);
});

test("pasted lines become a list without blanks or repeats", async () => {
  const { linesToList, listToLines } = await model();
  assert.deepEqual(linesToList("a\n\n a \r\nb\nb"), ["a", "b"]);
  assert.equal(listToLines(["a", "b"]), "a\nb");
});

test("a settings change sends every collector, so none is lost", async () => {
  const { settingsPatch } = await model();
  const patch = settingsPatch(
    { collectors: { extension: true, folder: false, agent: false } },
    { collectors: { agent: true } },
  );
  assert.deepEqual(patch.collectors, { extension: true, folder: false, agent: true });
});

test("agent filters become a query, and an empty filter is not a filter", async () => {
  const { agentQuery, hasAgentFilters } = await model();
  assert.equal(agentQuery({ agent: "claude", limit: undefined }), "?agent=claude&limit=50");
  assert.equal(hasAgentFilters({ limit: 5 }), false);
  assert.equal(hasAgentFilters({ repo: "pheasant-kb" }), true);
});

test("the trail page offers the four actions and the settings panel", () => {
  const page = read("TrailPage.tsx");
  for (const label of ["Remove", "Make private", "Not work", "Never this site", "Open in Builder"]) {
    assert.match(page, new RegExp(label));
  }
  assert.match(page, /captureApi\.putTrailSettings\(\{ never_collect: withEntry/);
  assert.match(page, /<TrailSettings \/>/);
  const settings = read("TrailSettings.tsx");
  assert.match(settings, /Passive collection/);
  assert.match(settings, /captureApi\.forgetTrail\(\{ all: true \}\)/);
  assert.match(settings, /Wipe my trail/);
});

test("the agent research page deletes by the filters it shows", () => {
  const page = read("AgentResearchPage.tsx");
  assert.match(page, /captureApi\.deleteAgentSearches\(applied\)/);
  assert.match(page, /captureApi\.deleteAgentSearch\(eventId\)/);
});

test("a trail schedule is read with sorted, unique days and checked before it is saved", async () => {
  const { scheduleOf, scheduleProblem, scheduleText, DEFAULT_SCHEDULE } = await model();
  assert.equal(scheduleOf(null), null);
  assert.deepEqual(scheduleOf({ days: [4, 0, 0, 9], start: "09:00", end: "17:00" }), { days: [0, 4], start: "09:00", end: "17:00" });
  assert.deepEqual(scheduleOf({}), { days: [0, 1, 2, 3, 4, 5, 6], start: "00:00", end: "24:00" });
  assert.equal(scheduleProblem(DEFAULT_SCHEDULE), null);
  assert.equal(scheduleProblem({ days: [], start: "09:00", end: "17:00" }), "Choose at least one day.");
  assert.equal(scheduleProblem({ days: [0], start: "9:00", end: "17:00" }), "Times are HH:MM.");
  assert.equal(scheduleProblem({ days: [0], start: "10:00", end: "10:00" }), "The start and end times must differ.");
  assert.equal(scheduleText(null), "Any time");
  assert.equal(scheduleText({ days: [0, 1, 2, 3, 4, 5, 6], start: "08:00", end: "18:00" }), "every day, 08:00 to 18:00");
  assert.equal(scheduleText({ days: [0, 4], start: "09:00", end: "17:00" }), "Mon, Fri, 09:00 to 17:00");
});

test("the trail settings offer a schedule editor with day switches and time fields", () => {
  const settings = read("TrailSettings.tsx");
  assert.match(settings, /Collect only on a schedule/);
  assert.match(settings, /Save schedule/);
  assert.match(settings, /type="time"/);
  assert.match(settings, /save\.mutate\(\{ schedule: null \}\)/);
  assert.match(settings, /disabled=\{scheduleError !== null\}/);
});
