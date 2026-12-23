import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { trustChips, settingsLabel, dayLabel, today } = await load("chat/trustModel.ts");
const { versionLabel, versionKey, holds, planText, resultText } = await load("browser/versions.ts");

const now = Date.parse("2026-12-14T12:00:00Z");
const cited = { index: 1, title: "a.md", relative_path: "a.md", source_id: "docs", snippet: "", used: true };
const past = { as_of: "2026-03-01T00:00:00Z", from: "2026-03-01T00:00:00Z", to: "2026-05-01T00:00:00Z", current: false, origin: "indexed" };
const latest = { as_of: null, from: "2026-05-01T00:00:00Z", to: null, current: true, origin: "indexed" };

test("a dated answer says its date where freshness would be", () => {
  const chips = trustChips({
    question: "q", answer: "a", mode: "llm", citations: [cited], facts: [], counts: {},
    freshness: { newest_visible_at: "2026-12-14T11:59:48Z", documents: 1 },
    as_of: { instant: "2026-04-01T23:59:59Z", complete_from: null, complete: false, notes: ["kept from later"] },
  }, now);
  assert.deepEqual(chips.map((chip) => chip.label), ["1 passage · 1 source", "As of Apr 1, 2026"]);
  assert.equal(chips[1].tone, "warn");
  assert.match(chips[1].title, /kept from later/);
});

test("the settings chip leads with the date only when one is set", () => {
  const state = { depth: null, sources: [], web: "default" };
  assert.equal(settingsLabel(state), "Auto length · all sources · web: default");
  assert.equal(settingsLabel({ ...state, asOf: "2026-04-01" }), "as of Apr 1, 2026 · Auto length · all sources · web: default");
});

test("a date is the same day in every time zone", () => {
  assert.equal(dayLabel("2026-04-01"), "Apr 1, 2026");
  assert.equal(dayLabel("2026-04-01T23:59:59Z"), "Apr 1, 2026");
  assert.equal(dayLabel(null), "");
  assert.equal(today(now), "2026-12-14");
});

test("a version is named by when it was current and where it came from", () => {
  assert.equal(versionLabel(latest), "Latest");
  assert.equal(versionLabel(past), "Mar 1, 2026 to May 1, 2026");
  assert.equal(versionLabel({ ...past, origin: "exa_snapshot" }), "Mar 1, 2026 to May 1, 2026 (from Exa)");
  assert.equal(versionKey(latest), "latest");
  assert.equal(holds(past, "2026-04-01T00:00:00Z"), true);
  assert.equal(holds(past, "2026-05-01T00:00:00Z"), false);
  assert.equal(holds(latest, "2026-05-01T00:00:00Z"), true);
});

test("past pages are priced before and accounted for after", () => {
  const plan = { asked: 25, remaining: 5, already_held: 0, estimate_dollars: 0.025, cost_dollars: 0, stored: [], missing: [], refused: [], as_of: "2026-06-01T23:59:59Z" };
  assert.equal(planText(plan), "25 pages for about $0.025 of Exa credit, then 5 pages more in later runs.");
  assert.match(planText({ ...plan, asked: 0, already_held: 3 }), /already held/);
  assert.equal(
    resultText({ ...plan, stored: [{}], missing: [{}, {}], remaining: 0, cost_dollars: 0.001 }),
    "1 page added as of Jun 1, 2026, 2 not held by Exa for that date. Cost $0.001.",
  );
});
