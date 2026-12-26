process.env.TZ = "America/New_York";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const HISTORY = join(fileURLToPath(new URL("../..", import.meta.url)), "extensions", "capture", "ui", "history");

async function model() {
  const source = readFileSync(join(HISTORY, "model.ts"), "utf8");
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2021 } }).outputText;
  return import(`data:text/javascript;base64,${Buffer.from(code).toString("base64")}`);
}

const turn = (id, at, voice, session = "s1", exchange = 1) => ({
  kind: "turn", id, at, voice, exchange, text: id, session: { id: session, guessed: false }, topics: [],
});

test("each view has its own address", async () => {
  const { TABS, historyTab } = await model();
  assert.deepEqual(TABS.map((tab) => tab.to), ["/ai-history", "/ai-history/channels", "/ai-history/topics", "/ai-history/products", "/ai-history/patterns"]);
  for (const tab of TABS) assert.equal(historyTab(tab.to), tab.id);
});

test("a day is the reader's own day, not UTC's", async () => {
  const { byDay, dayKey } = await model();
  assert.equal(dayKey("2026-12-15T03:30:00Z"), "2026-12-14");
  const days = byDay([turn("b", "2026-12-15T06:00:00Z", "you"), turn("a", "2026-12-15T03:30:00Z", "you")]);
  assert.deepEqual(days.map((day) => day.key), ["2026-12-15", "2026-12-14"]);
});

test("a session is one row that shows your last words in it", async () => {
  const { byDay, shownLine } = await model();
  const [day] = byDay([
    turn("reply2", "2026-12-15T18:05:00Z", "assistant", "s1", 2),
    turn("ask2", "2026-12-15T18:04:00Z", "you", "s1", 2),
    turn("other", "2026-12-15T18:03:30Z", "assistant", "s2", 1),
    turn("ask1", "2026-12-15T18:03:00Z", "you", "s1", 1),
  ]);
  assert.deepEqual(day.entries.map((entry) => entry.id), ["s1", "s2"]);
  assert.equal(day.entries[0].exchanges, 2);
  assert.equal(day.entries[0].at, "2026-12-15T18:03:00Z");
  assert.equal(shownLine(day.entries[0]).id, "ask1");
  assert.equal(shownLine(day.entries[1]).id, "other");
});

test("a week keeps seven days across the clock change", async () => {
  const { weekOf, shiftDays, validDay } = await model();
  const week = weekOf("2026-10-29");
  assert.deepEqual([week.days[0], week.days[6]], ["2026-10-29", "2026-11-04"]);
  assert.equal(new Set(week.days).size, 7);
  assert.equal(shiftDays("2026-03-01", -1), "2026-02-28");
  assert.equal(validDay("2026-13-45x"), null);
});

test("a session bar stays inside its week and stays wide enough to press", async () => {
  const { lanes, weekOf } = await model();
  const { since, until } = weekOf("2026-12-10");
  const at = (started_at, ended_at, id) => ({ id, started_at, ended_at, channel: { id: "c", name: "Kestrel" } });
  const [lane] = lanes([at("2026-12-09T12:00:00Z", "2026-12-10T12:00:00Z", "a"), at("2026-12-17T04:59:00Z", "2026-12-17T09:00:00Z", "b")], since, until);
  for (const bar of lane.bars) {
    assert.ok(bar.left >= 0 && bar.left + bar.width <= 100.001);
    assert.ok(bar.width >= 1.5);
  }
});

test("the headline says the one thing to do", async () => {
  const { headline } = await model();
  const product = (more) => ({ name: "Codex", way: "live", on: true, gap: false, import_due: false, ...more });
  const said = (products, paused = false) => headline({ products, settings: { paused } });
  assert.match(said([product({ on: false })]), /is off/);
  assert.equal(said([product({}), product({})]), "2 products are live.");
  assert.equal(said([product({}), product({ name: "ChatGPT", way: "import", import_due: true })]), "ChatGPT needs a new export.");
  assert.equal(said([product({ gap: true })]), "Codex has gone quiet.");
  assert.match(said([product({})], true), /paused/);
});

test("a rename reads as what changed, with who changed it", async () => {
  const { changeText, changeTitle } = await model();
  const change = { action: "renamed", object: "channel", made_by: "You", before: { name: "kestrel" }, after: { name: "Kestrel restart" } };
  assert.equal(changeTitle(change), "You renamed a channel");
  assert.equal(changeText(change), "“kestrel” is now “Kestrel restart”");
});

test("forgetting always counts first, and a count of nothing offers no removal", () => {
  const parts = readFileSync(join(HISTORY, "parts.tsx"), "utf8");
  assert.match(parts, /historyApi\.forget\(filters, true, everything\)/);
  assert.ok(parts.indexOf("Count what would go") < parts.indexOf("Forget them"));
});

test("text from a product is never put in the page as markup", () => {
  for (const name of readdirSync(HISTORY)) {
    assert.doesNotMatch(readFileSync(join(HISTORY, name), "utf8"), /dangerouslySetInnerHTML|innerHTML/, name);
  }
});
